"""
lab_setup_core.py - the steps of the attendee setup, with no screen code in it.

Every front end (the terminal checklist in lab_start.py, a web page later) uses the
same list of steps. A step has a status() that only reads local files, so a screen can
redraw it as often as it likes, and an action() that does the work and returns the new
status. Nothing here prints a secret: results name settings, never their values.

The order matters. The ACI fabric bootstrap logs in to the APIC, so it needs the ACI
password first. After that it runs in the background (it takes minutes) while the
attendee finishes the rest of .env:

    1. aci_password   add APIC_PASSWORD to .env (by hand); test the login; start the bootstrap
    2. bootstrap      the ACI fabric is built in the background; shows progress
    3. credentials    copy the AI and Intersight settings from the credentials file into .env
    4. nd_key         create the Nexus Dashboard API key and add it to .env (by hand); test it
    5. lab_check      run the lab check (five PASS lines)

State that costs a network call to learn (did the APIC login work, did ND answer) is
saved in logs/setup-state.json together with a short fingerprint of the .env values it
was tested with, so a screen can show the last result and drops it when those values change.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import env_setup  # noqa: E402

ENV = ROOT / ".env"
LOGS = ROOT / "logs"
BOOTSTRAP_STATUS = LOGS / "bootstrap-status.json"   # written by scripts/bootstrap_aci_fabric.py
BOOTSTRAP_LOG = LOGS / "bootstrap.log"
STATE_FILE = LOGS / "setup-state.json"
CREDENTIALS_DEFAULT = r"C:\Users\demouser\lab-credentials.txt"   # jump host
CREDENTIALS_LINUX = "/home/cisco/lab-info/setup-info.txt"         # Linux lab VM

PENDING, RUNNING, DONE, FAILED, BLOCKED = "pending", "running", "done", "failed", "blocked"


@dataclass
class Status:
    state: str                       # pending | running | done | failed | blocked
    detail: str = ""
    lines: list[str] = field(default_factory=list)   # extra output, e.g. the lab check lines


@dataclass
class Step:
    id: str
    title: str
    how: str                         # one line on what the attendee does or what happens
    status: Callable[[], Status]
    action: Callable[[], Status]
    manual: bool = False             # the attendee types something into .env
    edit_needed: Callable[[], bool] = lambda: False   # True while .env still needs that edit
    env_key: str = ""                # the .env setting a manual step asks for (a web page shows a field for it)


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------

def values() -> dict[str, str]:
    """The current .env, read fresh every time (people edit it while this runs)."""
    if not ENV.exists():
        return {}
    return {k: (v or "") for k, v in dotenv_values(ENV).items()}


def is_set(v: str | None) -> bool:
    return bool(v and v.strip()) and "CHANGE-ME" not in v


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _fingerprint(*parts: str) -> str:
    """A short hash of the values a test used, so a stored result is dropped when one of them
    changes. Ten hex characters of a SHA-256: it can't be turned back into the value."""
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()[:10]


def _save_result(step_id: str, ok: bool, detail: str, fp: str) -> None:
    state = _read_json(STATE_FILE)
    state[step_id] = {"ok": ok, "detail": detail, "fp": fp, "at": time.time()}
    try:
        LOGS.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(json.dumps(state), encoding="utf-8")
    except OSError:
        pass


def _saved_result(step_id: str, fp: str | None) -> dict | None:
    r = _read_json(STATE_FILE).get(step_id)
    if not r or (fp is not None and r.get("fp") != fp):
        return None
    return r


def _pid_alive(pid) -> bool:
    """Is that process still running? (os.kill(pid, 0) would END the process on Windows.)"""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        kernel = ctypes.windll.kernel32
        handle = kernel.OpenProcess(0x1000, False, pid)      # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def open_in_editor(path: Path) -> None:
    """Open a file in VS Code (or Notepad / nano). Returns at once."""
    has_code = shutil.which("code") is not None
    editor = "code" if has_code else ("notepad" if os.name == "nt" else "nano")
    subprocess.Popen(f'{editor} "{path}"', shell=True)


MANUAL_SETTINGS = ("APIC_PASSWORD", "ND_API_KEY")     # the two values the attendee types in


def set_env_value(key: str, value: str) -> int:
    """Write one of the manual settings into .env for a front end that has no editor to open.
    Only the two settings the attendee types in are allowed. Returns the number of characters
    saved; the value itself is never echoed or logged."""
    if key not in MANUAL_SETTINGS:
        raise ValueError(f"{key} is not a setting you enter by hand")
    value = value.strip()
    if not value or any(c in value for c in "\r\n\x00"):
        raise ValueError("Enter a value on one line")
    if not ENV.exists():
        shutil.copyfile(env_setup.EXAMPLE, ENV)
    lines = ENV.read_text(encoding="utf-8").splitlines(keepends=True)
    env_setup.set_value(lines, key, value)
    ENV.write_text("".join(lines), encoding="utf-8")
    return len(value)


def child_env() -> dict[str, str]:
    """The environment for the scripts the steps run (the lab check, the fabric bootstrap).
    The web page loads .env once, when it starts, but the steps change .env while it runs.
    Those scripts only fill in what is not already set, so without this they would see the old
    CHANGE-ME values. What is in the file now wins."""
    return {**os.environ, **values(), "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}


def credentials_file() -> Path:
    """The credentials file: LAB_CREDENTIALS_FILE if set, else the jump host default."""
    candidates = [os.environ.get("LAB_CREDENTIALS_FILE", ""), CREDENTIALS_LINUX, CREDENTIALS_DEFAULT,
                  str(Path.home() / "lab-credentials.txt")]
    for c in candidates:
        if c and Path(c).exists():
            return Path(c)
    return Path(os.environ.get("LAB_CREDENTIALS_FILE") or CREDENTIALS_DEFAULT)


# --------------------------------------------------------------------------
# checks that talk to a system
# --------------------------------------------------------------------------

def test_apic_login() -> tuple[bool, str]:
    """Log in to the APIC with what is in .env. Says what is wrong in plain words."""
    import requests
    v = values()
    url = (v.get("APIC_URL") or "").rstrip("/")
    if not is_set(url):
        return False, "APIC_URL is not set in .env"
    verify = (v.get("APIC_VERIFY_TLS") or "false").lower() == "true"
    if not verify:
        import urllib3
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    try:
        r = requests.post(f"{url}/api/aaaLogin.json", timeout=20, verify=verify, json={"aaaUser": {"attributes": {
            "name": v.get("APIC_USER", ""), "pwd": v.get("APIC_PASSWORD", "")}}})
    except requests.exceptions.RequestException as e:
        return False, f"Cannot reach the APIC at {url} ({type(e).__name__})"
    if r.status_code in (401, 403):
        return False, "The APIC rejected the user name or password. Check APIC_PASSWORD in .env"
    if not r.ok:
        return False, f"The APIC answered HTTP {r.status_code}"
    return True, "APIC login works"


_CHECK_LINE = re.compile(r"^\s*(PASS|FAIL)\s{2}(.{12}) (.*)$")


def run_check(only: str = "", timeout: int = 300) -> list[dict]:
    """Run scripts/check_lab.py and return one dict per line: ok, name, detail.
    The lab check already knows how to test each system, so it is not copied here."""
    cmd = [sys.executable, str(ROOT / "scripts" / "check_lab.py")] + (["--only", only] if only else [])
    try:
        proc = subprocess.run(cmd, cwd=ROOT, env=child_env(), capture_output=True, text=True, encoding="utf-8",
                              errors="replace", stdin=subprocess.DEVNULL, timeout=timeout)
    except subprocess.TimeoutExpired:
        return [{"ok": False, "name": only or "lab check", "detail": f"no answer after {timeout} seconds"}]
    rows = []
    for line in proc.stdout.splitlines():
        m = _CHECK_LINE.match(line)
        if m:
            rows.append({"ok": m[1] == "PASS", "name": m[2].strip(), "detail": m[3].strip()})
    if not rows:
        tail = (proc.stderr or proc.stdout).strip().splitlines()[-1:] or ["the check printed nothing"]
        rows.append({"ok": False, "name": only or "lab check", "detail": tail[0][:200]})
    return rows


# --------------------------------------------------------------------------
# the ACI bootstrap, in the background
# --------------------------------------------------------------------------

def bootstrap_status() -> Status:
    data = _read_json(BOOTSTRAP_STATUS)
    if not data:
        return Status(PENDING, "Not started. It starts when the ACI password has been tested")
    state, message = data.get("state"), data.get("message", "")
    registered, active, pending = (int(data.get(k) or 0) for k in ("registered", "active", "pending"))
    started = data.get("started") or data.get("updated") or time.time()
    minutes = max(0, int((time.time() - started) // 60))
    if state == "running":
        if not _pid_alive(data.get("pid")):
            return Status(FAILED, "The bootstrap stopped unexpectedly. See logs/bootstrap.log")
        if registered or pending:
            return Status(RUNNING, f"{active} of {registered} registered switches active, "
                                   f"{pending} waiting to be discovered ({minutes} min so far)")
        return Status(RUNNING, f"{message or 'Starting'} ({minutes} min so far)")
    if state == "done":
        return Status(DONE, f"The fabric is up: {active} switches active")
    return Status(FAILED, f"{message or 'The bootstrap failed'}. See logs/bootstrap.log")


EXPECTED_SWITCHES = 4     # the lab's fabric: 2 leaves and 2 spines


def expected_switches(v: dict) -> int:
    """How many active switches end the bootstrap. ACI_EXPECT_SWITCHES in .env changes it;
    0 means 'wait until nothing new has shown up for a couple of minutes' instead."""
    raw = (v.get("ACI_EXPECT_SWITCHES") or "").strip()
    try:
        return max(0, int(raw)) if raw else EXPECTED_SWITCHES
    except ValueError:
        return EXPECTED_SWITCHES


def start_bootstrap() -> Status:
    """Start scripts/bootstrap_aci_fabric.py in the background, unless it is already running
    or finished. Tests the APIC login first: a wrong password would make it retry for 30 minutes."""
    current = bootstrap_status()
    if current.state in (RUNNING, DONE):
        return current
    v = values()
    if (v.get("ACI_WRITE_MODE") or "on").lower() == "off":
        return Status(FAILED, "ACI_WRITE_MODE=off in .env stops the bootstrap from registering switches. Remove that line")
    ok, message = test_apic_login()
    if not ok:
        return Status(FAILED, message)
    LOGS.mkdir(parents=True, exist_ok=True)
    kwargs: dict = {}
    if os.name == "nt":      # detached, so it survives this window closing
        kwargs["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0x8) | \
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
    else:
        kwargs["start_new_session"] = True
    BOOTSTRAP_STATUS.unlink(missing_ok=True)
    cmd = [sys.executable, str(ROOT / "scripts" / "bootstrap_aci_fabric.py")]
    if expected_switches(v):
        cmd += ["--expect", str(expected_switches(v))]
    with open(BOOTSTRAP_LOG, "w", encoding="utf-8") as log:
        proc = subprocess.Popen(cmd, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                env=child_env(), **kwargs)
    # Say "running" at once, so a second press can't start a second copy; the script
    # replaces this with its own progress (and its own pid) as soon as it is up.
    BOOTSTRAP_STATUS.write_text(json.dumps({"state": "running", "message": "Starting", "updated": time.time(),
                                            "started": time.time(), "pid": proc.pid}), encoding="utf-8")
    return Status(RUNNING, "The ACI fabric bootstrap started in the background")


# --------------------------------------------------------------------------
# the steps
# --------------------------------------------------------------------------

def _aci_fp() -> str:
    v = values()
    return _fingerprint(v.get("APIC_URL", ""), v.get("APIC_USER", ""), v.get("APIC_PASSWORD", ""))


def aci_password_status() -> Status:
    if not is_set(values().get("APIC_PASSWORD")):
        return Status(PENDING, "APIC_PASSWORD still says CHANGE-ME. Add the ACI password from the guide")
    saved = _saved_result("aci_password", _aci_fp())
    if saved:
        return Status(DONE if saved["ok"] else FAILED, saved["detail"])
    return Status(PENDING, "Password entered. Run this step to test the login and start the bootstrap")


def aci_password_action() -> Status:
    if not is_set(values().get("APIC_PASSWORD")):
        return Status(PENDING, "APIC_PASSWORD is still CHANGE-ME in .env")
    ok, message = test_apic_login()
    _save_result("aci_password", ok, message, _aci_fp())
    if not ok:
        return Status(FAILED, message)
    boot = start_bootstrap()
    return Status(DONE, f"{message}. {boot.detail}")


def bootstrap_action() -> Status:
    return start_bootstrap()


def _missing_credentials(v: dict[str, str]) -> list[str]:
    missing = []
    if not env_setup.basic_credential_set(v) and not (is_set(v.get("LLM_CLIENT_ID")) and is_set(v.get("LLM_CLIENT_SECRET"))):
        missing.append("LLM_BASIC_AUTH")      # the usual route; a client id and secret pair also works
    for k in ("LLM_APP_KEY", "INTERSIGHT_KEY_ID"):
        if not is_set(v.get(k)):
            missing.append(k)
    key = v.get("INTERSIGHT_SECRET_KEY_FILE", "")
    if not is_set(key) or not env_setup.key_path(key).exists():
        missing.append("the Intersight key file")
    return missing


def credentials_status() -> Status:
    missing = _missing_credentials(values())
    if missing:
        return Status(PENDING, f"Still missing: {', '.join(missing)}")
    return Status(DONE, "The AI model and Intersight settings are in .env")


def import_from_file(path: Path) -> tuple[list[str], str]:
    """Copy the credentials file into .env. Returns the names set and the text it printed
    (names and character counts, never values)."""
    if not ENV.exists():
        shutil.copyfile(env_setup.EXAMPLE, ENV)
    lines = ENV.read_text(encoding="utf-8").splitlines(keepends=True)
    env_setup.add_missing(lines)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        applied = env_setup.import_credentials(lines, str(path))
    env_setup.tidy(lines)
    if applied:
        ENV.write_text("".join(lines), encoding="utf-8")
    return applied, out.getvalue()


def credentials_action() -> Status:
    path = credentials_file()
    # In the container the file is mounted at another path; say where it is on the VM
    where = os.environ.get("LAB_CREDENTIALS_DISPLAY") or path
    if not path.exists():
        return Status(FAILED, f"Credentials file not found: {where}")
    applied, text = import_from_file(path)
    names = applied
    shown = [line.strip() for line in text.splitlines() if line.strip().startswith(("from file", "Intersight"))]
    missing = _missing_credentials(values())
    if missing:
        return Status(FAILED, f"Imported {len(names)} setting(s), but still missing: {', '.join(missing)}", shown)
    return Status(DONE, f"Imported {len(names)} setting(s) from {where}", shown)


def _nd_fp() -> str:
    v = values()
    return _fingerprint(v.get("ND_URL", ""), v.get("ND_USER", ""), v.get("ND_API_KEY", ""))


def nd_key_status() -> Status:
    if not is_set(values().get("ND_API_KEY")):
        return Status(PENDING, "ND_API_KEY still says CHANGE-ME. Create the key in Nexus Dashboard and add it to .env")
    saved = _saved_result("nd_key", _nd_fp())
    if saved:
        return Status(DONE if saved["ok"] else FAILED, saved["detail"])
    return Status(PENDING, "Key entered. Run this step to test it against Nexus Dashboard")


def nd_key_action() -> Status:
    if not is_set(values().get("ND_API_KEY")):
        return Status(PENDING, "ND_API_KEY is still CHANGE-ME in .env")
    row = run_check("nd")[0]
    _save_result("nd_key", row["ok"], row["detail"], _nd_fp())
    return Status(DONE if row["ok"] else FAILED, row["detail"])


def lab_check_status() -> Status:
    saved = _saved_result("lab_check", None)
    if not saved:
        return Status(PENDING, "Run it when the other steps are done and the ACI fabric is up")
    return Status(DONE if saved["ok"] else FAILED, saved["detail"])


def lab_check_action() -> Status:
    boot = bootstrap_status()
    if boot.state == RUNNING:
        return Status(BLOCKED, f"The ACI fabric is still being built. Wait for it to finish, then run this. {boot.detail}")
    rows = run_check()
    failed = [r["name"] for r in rows if not r["ok"]]
    lines = [f"{'PASS' if r['ok'] else 'FAIL'}  {r['name']:<12} {r['detail']}" for r in rows]
    detail = (f"All {len(rows)} checks passed. You are ready for Task 1" if not failed
              else f"{len(failed)} of {len(rows)} failed: {', '.join(failed)}")
    _save_result("lab_check", not failed, detail, "")
    return Status(DONE if not failed else FAILED, detail, lines)


def steps() -> list[Step]:
    return [
        Step("aci_password", "Add the ACI password to .env",
             "Enter the ACI password from the guide when asked; it is saved to .env. "
             "Then it tests the login and starts the ACI fabric bootstrap",
             aci_password_status, aci_password_action, manual=True,
             edit_needed=lambda: not is_set(values().get("APIC_PASSWORD")), env_key="APIC_PASSWORD"),
        Step("bootstrap", "Build the ACI fabric (runs in the background)",
             "The simulator discovers its switches in waves. This takes several minutes; carry on with the next steps",
             bootstrap_status, bootstrap_action),
        Step("credentials", "Import the AI and Intersight settings",
             "Copies them from the credentials file into .env. Shows setting names only, never the values",
             credentials_status, credentials_action),
        Step("nd_key", "Create the Nexus Dashboard API key and add it to .env",
             "Create the key in Nexus Dashboard, then paste it when asked; it is saved to .env. Then it tests the key",
             nd_key_status, nd_key_action, manual=True,
             edit_needed=lambda: not is_set(values().get("ND_API_KEY")), env_key="ND_API_KEY"),
        Step("lab_check", "Run the lab check",
             "Tests Intersight, ACI, Nexus Dashboard and the AI model. Five PASS lines means you are ready",
             lab_check_status, lab_check_action),
    ]
