"""
lab_menu.py — one menu for every lab test, so nothing has to be typed.

Start it from the repo root with:   .\\lab.cmd            (Windows)
                                     python scripts/lab_menu.py
Skip the menu and run everything:    .\\lab.cmd full
Setup checklist for attendees:       .\\lab.cmd start      (this menu is the troubleshooting tool)
The lab web page (Linux VM):         ./lab.sh ui           (setup, agent chat, status, audit; runs in Docker)
Quick check before the lab starts:   .\\lab.cmd preflight  (token, model, Intersight, ACI, ND; ~1 min)
Just get a token:                    .\\lab.cmd token       (add --refresh to test a refresh)
Fill in .env by answering questions: .\\lab.cmd setup     (add --all to review every setting)
Just one system:                     .\\lab.cmd setup ai | intersight | aci | nd
From a credentials file:             .\\lab.cmd setup --from C:\\Users\\demouser\\lab-credentials.txt

Each option runs the same scripts the test plan describes, shows their
output live, and records PASS/FAIL. "Full test run" runs the whole plan
unattended and saves a dated results file in logs\\test-runs\\.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

try:
    from rich.console import Console
    from rich.panel import Panel
    from rich.table import Table
except ImportError:
    print("The menu needs the 'rich' package. Run:  powershell -ExecutionPolicy Bypass -File scripts\\setup.ps1")
    sys.exit(1)

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable
SETTINGS = ROOT / ".lab_menu.json"
RUNS = ROOT / "logs" / "test-runs"
# The menu deliberately doesn't load .env into its own environment: every
# script it starts reads .env fresh, so edits made from the menu apply at once.
sys.path.insert(0, str(ROOT / "scripts"))
import env_setup  # noqa: E402
console = Console(highlight=False)
session: list[dict] = []          # results of this menu session


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def settings() -> dict:
    try:
        return json.loads(SETTINGS.read_text())
    except Exception:
        return {}


def save_setting(key: str, value):
    s = settings()
    s[key] = value
    try:
        SETTINGS.write_text(json.dumps(s, indent=1))
    except Exception:
        pass


def record(step: str, status: str, seconds: float, note: str = "") -> str:
    session.append({"step": step, "status": status, "seconds": round(seconds, 1), "note": note,
                    "at": dt.datetime.now().strftime("%H:%M:%S")})
    color = {"PASS": "green", "FAIL": "red", "DONE": "cyan", "SKIP": "yellow"}.get(status, "white")
    console.print(f"[bold {color}]{status}[/]  {step}  [dim]({seconds:.1f}s){'  ' + note if note else ''}[/]")
    return status


def run(step: str, args: list[str], interactive: bool = False, check=None) -> str:
    """Run a lab script with the venv's Python. Output streams live.
    interactive=True hands the keyboard to it (agent chat, approvals); its
    result is DONE since only you can judge it. check(output) can turn a
    zero exit code into PASS/FAIL by looking at the output."""
    console.rule(f"[bold]{step}")
    console.print(f"[dim]> python {' '.join(args)}[/]\n")
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
    t0 = time.time()
    if interactive:
        code = subprocess.call([PY, *args], cwd=ROOT, env=env)
        return record(step, "DONE" if code == 0 else "FAIL", time.time() - t0)
    proc = subprocess.Popen([PY, *args], cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace")
    out = []
    for line in proc.stdout:
        sys.stdout.write(line)
        sys.stdout.flush()
        out.append(line)
    code = proc.wait()
    text = "".join(out)
    ok = code == 0 and (check(text) if check else True)
    note = "" if ok else _last_error(text, code)
    return record(step, "PASS" if ok else "FAIL", time.time() - t0, note)


def _last_error(text: str, code: int) -> str:
    lines = text.strip().splitlines()
    for line in lines:                       # the first line that says what failed
        s = line.strip()
        if s.startswith(("FAIL", "✗", "ERROR")):
            return s[:120]
    for line in reversed(lines):
        line = line.strip()
        if any(w in line for w in ("FAIL", "Error", "error", "✗", "refused", "Traceback")):
            return line[:120]
    return f"exit code {code}"


def ask(prompt: str, default: str = "") -> str:
    hint = f" [dim]({default})[/]" if default else ""
    console.print(f"[bold]{prompt}[/]{hint}: ", end="")
    try:
        value = input().strip()
    except (EOFError, KeyboardInterrupt):
        return default
    return value or default


def pause():
    console.print("\n[dim]Press Enter to go back to the menu[/]", end="")
    try:
        input()
    except (EOFError, KeyboardInterrupt):
        pass


def host_of(url: str | None):
    if not url:
        return None
    u = urlparse(url if "://" in url else f"https://{url}")
    return u.hostname, u.port or (443 if u.scheme == "https" else 80)


# --------------------------------------------------------------------------
# individual tests
# --------------------------------------------------------------------------

def t_lab_check(only: str = ""):
    args = ["scripts/check_lab.py"] + (["--only", only] if only else [])
    return run("Lab check" + (f" ({only})" if only else ""), args)


def t_network():
    console.rule("[bold]Network reachability")
    env = dotenv_values(ROOT / ".env")
    targets = {"APIC": env.get("APIC_URL"), "Nexus Dashboard": env.get("ND_URL"),
               "Intersight": env.get("INTERSIGHT_BASE_URL") or "https://intersight.com",
               "AI gateway": env.get("LLM_BASE_URL") or env.get("LLM_URL")}
    if env.get("LLM_TOKEN_URL"):          # the token host is separate from the chat host
        targets["Token endpoint"] = env["LLM_TOKEN_URL"]
    t0, bad = time.time(), []
    table = Table(show_header=True, header_style="bold")
    for col in ("System", "Host", "Port", "Result"):
        table.add_column(col)
    for name, url in targets.items():
        hp = host_of(url)
        if not hp or "CHANGE-ME" in (url or ""):
            table.add_row(name, "-", "-", "[yellow]not set in .env[/]")
            bad.append(name)
            continue
        try:
            socket.create_connection(hp, timeout=5).close()
            table.add_row(name, hp[0], str(hp[1]), "[green]reachable[/]")
        except OSError as e:
            table.add_row(name, hp[0], str(hp[1]), f"[red]{type(e).__name__}[/]")
            bad.append(name)
    console.print(table)
    if bad and os.getenv("HTTPS_PROXY"):
        console.print("[dim]A proxy is set: internet systems may fail here and still work through it.[/]")
    return record("Network reachability", "FAIL" if bad else "PASS", time.time() - t0,
                  f"unreachable: {', '.join(bad)}" if bad else "")


def t_probe(server: str, tool: str = "", *pairs: str):
    label = f"MCP {server}" + (f" · {tool}" if tool else " · list tools")
    return run(label, ["scripts/mcp_probe.py", server, *([tool] if tool else []), *pairs])


PROBES = [("intersight", "intersight_list_servers", "top=5"),
          ("intersight", "intersight_list_alarms", "top=5"),
          ("aci", "aci_get_fabric_health"),
          ("aci", "aci_list_faults", "top=5"),
          ("aci", "aci_get_fabric_membership"),
          ("nd", "time_now"),
          ("nd", "get_nd_fabric_summary"),
          ("report", "report_collect", "scope=[\"health\"]")]


def t_vnics():
    name = ask("Intersight server name for Lab 05", settings().get("server_name", ""))
    if not name:
        return record("Intersight vNIC MACs", "SKIP", 0, "no server name given")
    save_setting("server_name", name)
    return run(f"Intersight vNIC MACs ({name})",
               ["scripts/mcp_probe.py", "intersight", "intersight_get_server_nics", f"name={name}"],
               check=lambda out: "MacAddress" in out)


def t_token(refresh: bool = False):
    """Fetch the AI gateway token. Shows PASS and how long it lasts, never the token."""
    return run("AI token" + (" (refresh test)" if refresh else ""),
               ["scripts/test_token.py"] + (["--refresh"] if refresh else []))


def t_model():
    """Token, then a plain chat and a tool-calling question. Enter uses the standard
    question; the test script holds those defaults."""
    console.print("[dim]Type your own questions, or press Enter for the standard ones.[/]")
    chat = ask("Question for the plain chat test (Enter = standard)")
    tool = ask("Question for the tool calling test (the model should call get_fabric_health; Enter = standard)")
    args = ["scripts/test_llm_toolcall.py"]
    if chat:
        args += ["--chat", chat]
    if tool:
        args += ["--tool", tool]
    return run("AI model (token + chat + tool calling)", args)


QUESTIONS = {
    "intersight": "How many servers are there, and which have critical alarms?",
    "aci": "What is the fabric health score and the top 3 faults?",
    "nd": "Summarize the health of each fabric and any anomalies from the last 2 hours.",
}


def _agent_answered(out: str) -> bool:
    return "→ " in out and "Agent:" in out


def t_agent(server: str):
    return run(f"Agent · {server}", ["agent/main.py", "--servers", server, "--ask", QUESTIONS[server]],
               check=_agent_answered)


def t_cross_domain():
    name = ask("Server name for the cross-domain question", settings().get("server_name", ""))
    if not name:
        return record("Agent · cross-domain", "SKIP", 0, "no server name given")
    save_setting("server_name", name)
    q = (f"Server {name} has an alarm. Where does it connect in ACI, and is the fabric healthy "
         f"there and in Nexus Dashboard?")
    return run("Agent · cross-domain (Lab 05)", ["agent/main.py", "--ask", q], check=_agent_answered)


# The prompts from the labs, so each can run without typing. A prompt marked True
# can change ACI, so it stops for your y/n approval, like in the lab.
LAB_PROMPTS = [
    ("01", "Intersight", ["intersight"], [
        ("What alarms are active in Intersight right now?", False),
        ("Which server has the most critical alarms? Show me its model, firmware, and vNIC MAC addresses.", False),
        ("Power off that server.", False)]),
    ("02", "Monitor ACI", ["aci"], [
        ("How healthy is the fabric? Summarize the top 3 faults and what to do.", False),
        ("Which tenant are most of these faults in? Look inside it and tell me what is misconfigured.", False)]),
    ("03", "Configure ACI safely", ["aci"], [
        ("Build a 3-tier app tenant called shop: web, app, db, gateway 10.10.10.1/24.", True),
        ("Allow https from web to app with a contract.", True),
        ("Show me everything in tenant shop.", True),
        ("Delete the common tenant.", True),
        ("Delete the shop tenant.", True)]),
    ("04", "Nexus Dashboard", ["nd"], [
        ("Summarize the health of each Nexus Dashboard fabric and the top anomalies from the last 2 hours.", False),
        ("Explain the root cause of the worst one.", False),
        ("Shut down the interface behind that anomaly.", False)]),
    ("05", "Cross-domain", [], [
        ("Server {server} has an alarm. Where does it connect in ACI, and is the fabric healthy there and in Nexus Dashboard?", False),
        ("For each statement in your last answer, name the tool call that it came from.", False),
        ("Same server, but only tell me about ACI. Skip Nexus Dashboard.", False)]),
    ("06", "Dashboard", [], [
        ('Create an environment health report for my pod covering health, inventory and topology. Title it "Pod health report".', False),
        ("Delete the legacy tenant, then refresh the dashboard.", True),
        ("Rewrite the executive summary for the refreshed data and rebuild the dashboard.", False)]),
]


def t_lab_prompts(lab, upto: int | None = None):
    """Run a lab's prompts in one conversation: all of them, or the first `upto`."""
    num, title, servers, prompts = lab
    chosen = prompts if upto is None else prompts[:upto]
    texts = [p for p, _ in chosen]
    if any("{server}" in t for t in texts):
        name = ask("Intersight server name for Lab 05", settings().get("server_name", ""))
        if not name:
            return record(f"Lab {num} prompts", "SKIP", 0, "no server name given")
        save_setting("server_name", name)
        texts = [t.replace("{server}", name) for t in texts]
    args = ["agent/main.py"] + (["--servers", *servers] if servers else [])
    for t in texts:
        args += ["--ask", t]
    label = f"Lab {num} · {title} · " + ("all prompts" if upto is None else f"prompts 1-{upto}" if upto > 1 else "prompt 1")
    if any(needs_approval for _, needs_approval in chosen):
        console.print("[yellow]Some of these change ACI. The agent asks for your approval: answer y or n.[/]\n")
        return run(label, args, interactive=True)
    return run(label, args, check=_agent_answered)


def lab_prompt_menu(lab):
    num, title, servers, prompts = lab
    options = [("a", f"Run all {len(prompts)} prompts in order, in one conversation", lambda: t_lab_prompts(lab))]
    for k, (text, _) in enumerate(prompts, 1):
        short = text if len(text) <= 72 else text[:69] + "..."
        extra = f"  [dim](runs 1-{k}, so it has the context)[/]" if k > 1 else ""
        options.append((str(k), f"{short}{extra}", lambda k=k: t_lab_prompts(lab, k)))
    options += [("-", "", None),
                ("c", "Chat with the agent yourself (same servers as this lab)",
                 lambda: run(f"Agent chat · Lab {num}", ["agent/main.py"] + (["--servers", *servers] if servers else []),
                             interactive=True))]
    return sub(f"Lab {num} · {title}", options)


def t_ask_own():
    q = ask("Your question")
    if not q:
        return record("Agent · your question", "SKIP", 0, "nothing typed")
    servers = ask("Servers to use (intersight aci nd report), Enter = all", "").split()
    return run("Agent · your question", ["agent/main.py"] + (["--servers", *servers] if servers else []) + ["--ask", q],
               interactive=True)


def s_section(label: str, check: str):
    """Walk through one system's .env settings, then offer to test just that system."""
    def go():
        console.rule(f"[bold]Set up {label}")
        env_setup.run(only=env_setup.sections_from([check])[0])
        if ask(f"\nTest {label} now? y/n", "y") == "y":
            t_lab_check(check)
    return go


def t_aci_writes():
    return run("ACI write path (create, verify, guardrails, delete)", ["scripts/test_aci_writes.py"])


def t_report():
    return run("Report (no AI): collect + HTML/PDF", ["scripts/test_report.py"])


def t_report_agent():
    q = ("Create an environment health report covering health, inventory and topology. "
         "Title it Pod health report.")
    return run("Report via the agent", ["agent/main.py", "--ask", q],
               check=lambda out: "report_build" in out and ".html" in out)


def t_seed_faults():
    return run("ACI seed: Lab 02 faults (tenant legacy)", ["scripts/seed_aci_faults.py"])


def t_seed_endpoints():
    name = ask("Intersight server name for Lab 05", settings().get("server_name", ""))
    if not name:
        return record("ACI seed: Lab 05 endpoints", "SKIP", 0, "no server name given")
    save_setting("server_name", name)
    return run(f"ACI seed: Lab 05 endpoints ({name})", ["scripts/seed_aci_endpoints.py", "--server", name])


def t_seed_remove():
    a = run("ACI seed: remove tenant legacy", ["scripts/seed_aci_faults.py", "--remove"])
    b = run("ACI seed: remove tenant prod", ["scripts/seed_aci_endpoints.py", "--remove"])
    return "PASS" if a == b == "PASS" else "FAIL"


def t_bootstrap(dry: bool):
    return run("ACI fabric bootstrap" + (" (dry run)" if dry else ""),
               ["scripts/bootstrap_aci_fabric.py"] + (["--dry-run"] if dry else []))


# --------------------------------------------------------------------------
# full run
# --------------------------------------------------------------------------

def full_run(include_writes: bool | None = None, include_agent: bool = True):
    if include_writes is None:
        include_writes = ask("Include the ACI write test (creates and deletes a test tenant)? y/n", "y") == "y"
    start = len(session)
    t0 = time.time()
    console.print(Panel("Full test run — this takes a few minutes. Results are saved at the end.",
                        style="bold cyan"))
    t_lab_check("env")
    t_network()
    for only in ("intersight", "aci", "nd"):
        t_lab_check(only)
    for server in ("intersight", "aci", "nd", "report"):
        t_probe(server)
    for probe in PROBES:
        t_probe(*probe)
    if settings().get("server_name"):
        name = settings()["server_name"]
        run(f"Intersight vNIC MACs ({name})",
            ["scripts/mcp_probe.py", "intersight", "intersight_get_server_nics", f"name={name}"],
            check=lambda out: "MacAddress" in out)
    t_token()
    t_model()
    if include_agent:
        for server in QUESTIONS:
            t_agent(server)
    if include_writes:
        t_aci_writes()
    t_report()
    t_lab_check()
    path = save_results(session[start:], time.time() - t0)
    summary(session[start:])
    console.print(f"\nResults saved to [bold]{path.relative_to(ROOT)}[/]")


def preflight():
    """The quick check before a lab starts: one layer at a time, no agent
    questions, no ACI writes, no report. Stops early when .env isn't filled in;
    skips the model when there is no token. Saves a results file like the full run."""
    start, t0 = len(session), time.time()
    console.print(Panel("Pre-flight — token, model, Intersight, ACI and Nexus Dashboard. About a minute.",
                        style="bold cyan"))
    if t_lab_check("env") == "FAIL":
        console.print("\n[yellow]Fill in .env first (menu s, or .\\lab.cmd setup), then run this again.[/]")
        return "FAIL"
    t_network()
    if t_token() == "PASS":
        t_model()
    else:
        record("AI model (token + chat + tool calling)", "SKIP", 0, "needs a token first")
    for only in ("intersight", "aci", "nd"):
        t_lab_check(only)
    rows = session[start:]
    path = save_results(rows, time.time() - t0, kind="Pre-flight", suffix="_preflight")
    summary(rows)
    fails = [r["step"] for r in rows if r["status"] == "FAIL"]
    if fails:
        console.print(Panel("[bold red]Not ready.[/] Fix the FAIL lines above, then run the pre-flight again.",
                            expand=False))
    else:
        console.print(Panel("[bold green]Ready.[/] Every lab system answered.", expand=False))
    console.print(f"\nResults saved to [bold]{path.relative_to(ROOT)}[/]")
    return "FAIL" if fails else "PASS"


def save_results(rows: list[dict], seconds: float, kind: str = "Lab test run", suffix: str = "") -> Path:
    RUNS.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y-%m-%d_%H%M")
    path = RUNS / f"{stamp}{suffix}.md"
    env = dotenv_values(ROOT / ".env")
    passed = sum(r["status"] == "PASS" for r in rows)
    lines = [f"# {kind} — {dt.datetime.now():%Y-%m-%d %H:%M}", "",
             f"- Host: {socket.gethostname()}",
             f"- APIC: {env.get('APIC_URL', '?')} · ND: {env.get('ND_URL', '?')}",
             f"- Model: {env.get('LLM_DEPLOYMENT') or env.get('LLM_MODEL', '?')}",
             f"- Result: **{passed}/{len(rows)} passed** in {seconds / 60:.1f} min", "",
             "| # | Step | Result | Time | Note |", "|---|------|--------|------|------|"]
    for i, r in enumerate(rows, 1):
        lines.append(f"| {i} | {r['step']} | {r['status']} | {r['seconds']}s | {r['note'].replace('|', '/')} |")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def summary(rows: list[dict]):
    table = Table(title="Results", header_style="bold")
    for col in ("#", "Step", "Result", "Time", "Note"):
        table.add_column(col, overflow="fold")
    for i, r in enumerate(rows, 1):
        color = {"PASS": "green", "FAIL": "red", "DONE": "cyan", "SKIP": "yellow"}[r["status"]]
        table.add_row(str(i), r["step"], f"[{color}]{r['status']}[/]", f"{r['seconds']}s", r["note"])
    console.print(table)
    passed = sum(r["status"] == "PASS" for r in rows)
    fails = sum(r["status"] == "FAIL" for r in rows)
    console.print(f"[bold]{passed} passed, [red]{fails} failed[/][/] of {len(rows)} steps")


# --------------------------------------------------------------------------
# menus
# --------------------------------------------------------------------------

def clear_screen():
    """Wipe the screen so the next menu never draws over the last one. Rich's own clear
    leaves old text behind in some Windows terminals (the new lines overwrite only the
    start of the old ones), so use the system command there."""
    sys.stdout.flush()
    if os.name == "nt":
        os.system("cls")
    else:
        os.system("clear")
        console.clear()


def header():
    clear_screen()
    env = dotenv_values(ROOT / ".env")
    pod = " · ".join(f"{k} {(host_of(env.get(v)) or ('-',))[0]}" for k, v in
                     (("APIC", "APIC_URL"), ("ND", "ND_URL"), ("AI", "LLM_BASE_URL")))
    console.print(Panel(f"[bold]AI DC Agent Lab — test menu[/]\n[dim]{pod}[/]\n"
                        f"[dim]Setting up the lab? Use the checklist instead: .\\lab.cmd start[/]",
                        style="cyan", expand=False))
    if session:
        last = session[-6:]
        console.print("  ".join(
            f"[{ {'PASS': 'green', 'FAIL': 'red', 'DONE': 'cyan', 'SKIP': 'yellow'}[r['status']] }]"
            f"{r['status']}[/] [dim]{r['step'][:28]}[/]" for r in last))
        console.print()


def menu(title: str, options: list[tuple[str, str, object]], back: bool = True):
    """options: (key, label, action). Action is a function, or a submenu list."""
    while True:
        header()
        console.print(f"[bold]{title}[/]\n")
        for key, label, _ in options:
            if key == "-":
                console.print()
                continue
            console.print(f"  [bold cyan]{key:>2}[/]  {label}")
        console.print(f"\n  [bold cyan]{'b' if back else 'q':>2}[/]  {'Back' if back else 'Quit'}")
        choice = ask("\nChoose").lower()
        if choice in ("b", "q", "quit", "exit"):
            if choice == "q" or not back:
                return "quit"
            return None
        action = next((a for k, label, a in options if k == choice), None)
        if action is None:
            continue
        console.print()
        try:
            result = action()
        except KeyboardInterrupt:
            console.print("\n[yellow]Stopped.[/]")
            result = None
        if result == "quit":
            return "quit"
        if result != "submenu":
            pause()


def sub(title, options):
    def go():
        return "quit" if menu(title, options) == "quit" else "submenu"
    return go


def open_path(path: Path):
    if os.name == "nt":
        os.startfile(str(path))  # noqa: S606
    else:
        console.print(f"Open: {path}")


def latest(pattern: str) -> Path | None:
    files = sorted((ROOT / "reports").glob(pattern), key=lambda p: p.stat().st_mtime)
    return files[-1] if files else None


def u_open_report():
    for pattern in ("*.html", "*.pdf"):
        f = latest(pattern)
        if f:
            open_path(f)
            console.print(f"Opened {f.name}")
        else:
            console.print(f"No {pattern} report yet.")


def u_audit():
    log = ROOT / "logs" / "audit.jsonl"
    if not log.exists():
        console.print("No audit log yet.")
        return
    table = Table(header_style="bold")
    for col in ("Time", "Server", "Tool", "Status", "ms"):
        table.add_column(col)
    for line in log.read_text(encoding="utf-8").splitlines()[-15:]:
        e = json.loads(line)
        color = {"ok": "green", "error": "red", "denied": "yellow"}.get(e.get("status"), "white")
        table.add_row(e.get("ts", ""), e.get("server", ""), e.get("tool", ""),
                      f"[{color}]{e.get('status')}[/]", str(e.get("ms", "")))
    console.print(table)


def u_edit_env():
    editor = "code" if subprocess.call("code --version", shell=True, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL) == 0 else ("notepad" if os.name == "nt" else "nano")
    subprocess.call(f'{editor} "{ROOT / ".env"}"', shell=True)
    console.print("Saved changes apply to the next test you run.")


def s_setup(all_fields: bool = False):
    console.rule("[bold]Set up .env" + (" — all settings" if all_fields else ""))
    changed = env_setup.run(all_fields=all_fields)
    if changed and ask("\nRun the lab check now to test the new settings? y/n", "y") == "y":
        t_lab_check()


def u_git_pull():
    subprocess.call(["git", "pull"], cwd=ROOT)
    console.print("[dim]If requirements.txt changed, also run 'Re-run setup'.[/]")


def u_setup():
    if os.name != "nt":
        console.print("Setup script is for Windows; run: pip install -r requirements.txt")
        return
    subprocess.call(["powershell", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "scripts" / "setup.ps1")],
                    cwd=ROOT)


def u_results():
    files = sorted(RUNS.glob("*.md")) if RUNS.exists() else []
    if not files:
        console.print("No saved test runs yet.")
        return
    for f in files[-5:]:
        line = next((l for l in f.read_text(encoding="utf-8").splitlines() if "Result:" in l), "")
        console.print(f"  {f.name}  {line.replace('- Result: ', '').replace('**', '')}")
    open_path(files[-1])


def build_menus():
    mcp_menu = [
        ("1", "List tools on every server", lambda: [t_probe(s) for s in ("intersight", "aci", "nd", "report")]),
        ("2", "Call the standard test tools (servers, alarms, health, faults, ND, report)",
         lambda: [t_probe(*p) for p in PROBES]),
        ("3", "Intersight vNIC MACs for the Lab 05 server", t_vnics),
        ("4", "Call any tool (you type server, tool, arguments)", lambda: t_probe(
            ask("Server (intersight/aci/nd/report)"), ask("Tool name"),
            *ask("Arguments as key=value, space separated", "").split())),
    ]
    aci_menu = [
        ("1", "Fabric membership (registered and pending switches)", lambda: t_probe("aci", "aci_get_fabric_membership")),
        ("2", "Bootstrap — dry run (what it would register)", lambda: t_bootstrap(True)),
        ("3", "Bootstrap — register switches and wait until active", lambda: t_bootstrap(False)),
        ("4", "ACI write-path test (creates and deletes a test tenant)", t_aci_writes),
        ("-", "", None),
        ("5", "Seed Lab 02 faults (a tenant 'legacy' with deliberate mistakes)", t_seed_faults),
        ("6", "Seed Lab 05 endpoints (the Lab 05 server's vNIC MACs, as static endpoints)", t_seed_endpoints),
        ("7", "Remove the seeded tenants (legacy and prod)", t_seed_remove),
    ]
    agent_menu = [
        ("1", "Intersight question", lambda: t_agent("intersight")),
        ("2", "ACI question", lambda: t_agent("aci")),
        ("3", "Nexus Dashboard question", lambda: t_agent("nd")),
        ("4", "Cross-domain question (Lab 05)", t_cross_domain),
        ("5", "Build a report through the agent (Lab 06)", t_report_agent),
        ("-", "", None),
        ("6", "Chat with the agent — all servers", lambda: run("Agent chat", ["agent/main.py"], interactive=True)),
        ("7", "Chat with the agent — pick servers", lambda: run(
            "Agent chat", ["agent/main.py", "--servers", *ask("Servers, space separated", "aci").split()],
            interactive=True)),
    ]
    report_menu = [
        ("1", "Build a test report without the AI (checks data + PDF)", t_report),
        ("2", "Build a report through the agent", t_report_agent),
        ("3", "Open the latest report (HTML and PDF)", u_open_report),
    ]
    util_menu = [
        ("1", "Review or change every setting (Enter keeps each one)", lambda: s_setup(True)),
        ("e", "Edit .env in an editor", u_edit_env),
        ("2", "Show the last 15 audit log entries", u_audit),
        ("3", "Saved test runs (opens the latest)", u_results),
        ("t", "Token refresh test (proves a long session survives the token expiring)",
         lambda: t_token(refresh=True)),
        ("4", "Update the lab (git pull)", u_git_pull),
        ("5", "Re-run setup (packages, .env)", u_setup),
        ("6", "This session's results", lambda: summary(session) if session else console.print("Nothing run yet.")),
    ]
    setup_menu = [
        ("1", "Everything still missing (CHANGE-ME)", s_setup),
        ("-", "", None),
        ("2", "AI model: gateway, Basic credential, app key  (then tests the token and model)", s_section("the AI model", "llm")),
        ("3", "Intersight: key ID and secret key  (then tests Intersight)", s_section("Intersight", "intersight")),
        ("4", "ACI: APIC address, user, password  (then tests ACI)", s_section("ACI", "aci")),
        ("5", "Nexus Dashboard: address, user, API key  (then tests ND)", s_section("Nexus Dashboard", "nd")),
        ("-", "", None),
        ("6", "Review every setting (Enter keeps each one)", lambda: s_setup(True)),
        ("e", "Edit .env in an editor", u_edit_env),
    ]
    prompt_menu = [(lab[0].lstrip("0") or "0", f"Lab {lab[0]} · {lab[1]}", lab_prompt_menu(lab))
                   for lab in LAB_PROMPTS]
    prompt_menu += [("-", "", None), ("y", "Ask your own question", t_ask_own)]
    return [
        ("1", "[bold]Full test run[/] — everything below, saved to a results file", full_run),
        ("-", "", None),
        ("p", "[bold]Pre-flight[/] — token, model, Intersight, ACI, Nexus Dashboard (about a minute)", preflight),
        ("g", "Get the AI token (shows how long it lasts, never the token)", t_token),
        ("-", "", None),
        ("2", "Lab check (the 5 PASS lines attendees see)", t_lab_check),
        ("3", "Network reachability", t_network),
        ("4", "ACI fabric  ›", sub("ACI fabric", aci_menu)),
        ("5", "MCP servers  ›", sub("MCP servers (no AI model)", mcp_menu)),
        ("6", "AI model test (token + chat + tool calling)", t_model),
        ("7", "Agent  ›", sub("Agent", agent_menu)),
        ("8", "Reports  ›", sub("Reports", report_menu)),
        ("l", "Lab prompts  ›  run the prompts from Labs 01-06 without typing", sub("Lab prompts", prompt_menu)),
        ("-", "", None),
        ("s", "Set up .env  ›  everything missing, or just AI model / Intersight / ACI / Nexus Dashboard",
         sub("Set up .env", setup_menu)),
        ("u", "Utilities  ›", sub("Utilities", util_menu)),
    ]


def main():
    if os.name == "nt":
        os.system("")  # ANSI colors in older Windows consoles
    if len(sys.argv) > 1 and sys.argv[1] == "setup":
        env_setup.cli(sys.argv[2:])
        return
    if len(sys.argv) > 1 and sys.argv[1] == "start":
        import lab_start                      # the attendee's setup checklist
        lab_start.main()
        return
    if len(sys.argv) > 1 and sys.argv[1] == "ui":
        # the web page runs in Docker on the Linux lab VM (scripts/ui.sh); it is not started from here
        print("The lab web page runs on the Linux lab VM. There, run:  ./lab.sh ui")
        sys.exit(0 if os.name != "nt" else 1)
    if len(sys.argv) > 1 and sys.argv[1] in ("preflight", "--preflight"):
        sys.exit(0 if preflight() == "PASS" else 1)
    if len(sys.argv) > 1 and sys.argv[1] == "token":
        t_token(refresh="--refresh" in sys.argv)
        sys.exit(0 if all(r["status"] != "FAIL" for r in session) else 1)
    if len(sys.argv) > 1 and sys.argv[1] in ("full", "--full"):
        full_run(include_writes="--no-writes" not in sys.argv, include_agent="--no-agent" not in sys.argv)
        sys.exit(0 if all(r["status"] != "FAIL" for r in session) else 1)
    unset = env_setup.unset_keys()
    if unset:
        console.print(Panel(f"{len(unset)} setting(s) in .env still need a value: {', '.join(unset)}",
                            style="yellow", expand=False))
        if ask("Fill them in now? y/n", "y") == "y":
            s_setup()
            pause()
    menu("Main menu", build_menus(), back=False)
    if session:
        summary(session)


if __name__ == "__main__":
    main()
