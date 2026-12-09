"""
env_setup.py — fill in .env by answering questions instead of editing the file.

    python scripts/env_setup.py          # ask only for what's missing (CHANGE-ME)
    python scripts/env_setup.py --all    # walk through every main setting (Enter keeps the current value)
    python scripts/env_setup.py intersight   # just one system: ai, intersight, aci or nd
    python scripts/env_setup.py --from C:\\path\\lab-credentials.txt
                                         # copy the values from a credentials file into .env first,
                                         # then ask for whatever is still missing (see docs/lab-credentials.example.txt)

Also in the test menu (.\\lab.cmd -> s), and offered automatically when .env
still has CHANGE-ME values.

What it does:
  * creates .env from .env.example if there isn't one
  * adds settings that are in .env.example but missing from .env (new
    settings arrive with git pull)
  * asks for each CHANGE-ME value, hiding passwords and keys as you type
  * tidies URLs (adds https://, drops a trailing slash)
  * offers to save the Intersight secret key if the key file doesn't exist
  * writes values back in place, keeping every comment and the file's layout
"""
from __future__ import annotations

import getpass
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV, EXAMPLE = ROOT / ".env", ROOT / ".env.example"

# The settings people fill in, in the order they're asked.
# kind: url | secret | text | path | choice:<a>/<b>
FIELDS = [
    ("AI model", [
        ("LLM_BASE_URL", "AI gateway address", "https://chat-ai.cisco.com — the part before /openai/...", "url"),
        ("LLM_TOKEN_URL", "Token endpoint", "where the client id and secret are traded for a token", "url"),
        ("LLM_BASIC_AUTH", "Basic credential (one value)", "the whole Basic value from your curl test (base64 of client_id:client_secret). Press Enter to type the client id and secret separately instead", "secret"),
        ("LLM_CLIENT_ID", "Token client id", "the part before the colon in your Basic credential (skipped when the Basic credential is set)", "text"),
        ("LLM_CLIENT_SECRET", "Token client secret", "the part after the colon in your Basic credential", "secret"),
        ("LLM_APP_KEY", "AI gateway app key", "the appkey value sent inside each request", "secret"),
        ("LLM_DEPLOYMENT", "Model deployment name", "the model name, as it appears in the gateway URL", "text"),
    ]),
    ("Intersight", [
        ("INTERSIGHT_KEY_ID", "Intersight API key ID", "the long ID shown with the read-only API key", "text"),
        ("INTERSIGHT_SECRET_KEY_FILE", "Intersight secret key file", "keys\\intersight.pem puts it in the repo folder, next to .env (or a full path)", "path"),
        ("INTERSIGHT_BASE_URL", "Intersight address", "https://intersight.com unless you use an appliance", "url"),
    ]),
    ("ACI", [
        ("APIC_URL", "APIC address", "IP or hostname of the ACI simulator", "url"),
        ("APIC_USER", "APIC username", "", "text"),
        ("APIC_PASSWORD", "APIC password", "", "secret"),
    ]),
    ("Nexus Dashboard", [
        ("ND_URL", "Nexus Dashboard address", "IP or hostname", "url"),
        ("ND_USER", "Nexus Dashboard username", "the user the API key belongs to", "text"),
        ("ND_API_KEY", "Nexus Dashboard API key", "ND: user menu > Manage API keys > Add API key", "secret"),
    ]),
    ("Lab behaviour (optional)", [
        ("ACI_WRITE_MODE", "ACI write tools", "on = offered (Lab 03), off = read-only server", "choice:on/off"),
        ("ACI_DRY_RUN", "ACI dry run", "true = writes only show the JSON they'd send", "choice:false/true"),
        ("ACI_WRITE_TENANT_PREFIX", "Limit ACI writes to tenants starting with", "blank = no limit, e.g. lab-", "text"),
        ("REPORT_BROWSER", "Browser for PDF reports", "blank = find Edge automatically", "path"),
    ]),
]
OPTIONAL = {"ACI_WRITE_TENANT_PREFIX", "REPORT_BROWSER", "ACI_WRITE_MODE", "ACI_DRY_RUN", "LLM_BASIC_AUTH",
            "INTERSIGHT_BASE_URL"}
# Settings that are built from others, or that older .env files still carry but
# the lab no longer needs. A leftover CHANGE-ME in these is not a problem.
# LLM_BASIC_AUTH is optional: when it's set, the client id and secret aren't needed.
IGNORED_WHEN_UNSET = {"LLM_URL", "LLM_API_KEY", "LLM_API_KEY_HEADER", "LLM_BASIC_AUTH"}
CLIENT_KEYS = {"LLM_CLIENT_ID", "LLM_CLIENT_SECRET"}

# Settings the code now defaults itself. An older .env may still carry them with
# exactly these values; tidy() drops those lines so only real choices remain.
# A line with any other value is somebody's choice and stays.
BUILT_IN_DEFAULTS = {
    "LLM_URL": "${LLM_BASE_URL}/openai/deployments/${LLM_DEPLOYMENT}/chat/completions",
    "LLM_MODEL": "${LLM_DEPLOYMENT}", "LLM_FORMAT": "openai", "LLM_SEND_MODEL": "false",
    "LLM_STOP": "<|im_end|>", "LLM_API_VERSION": "", "LLM_VERIFY_TLS": "true",
    "LLM_APP_KEY_FIELD": "user", "LLM_APP_KEY_JSON_KEY": "appkey",
    "APIC_VERIFY_TLS": "false", "ND_VERIFY_TLS": "false",
    "INTERSIGHT_BASE_URL": "https://intersight.com",
    "ACI_WRITE_MODE": "on", "ACI_DRY_RUN": "false", "ACI_PROTECTED_TENANTS": "common,infra,mgmt",
    "ACI_WRITE_TENANT_PREFIX": "", "REPORT_BROWSER": "", "REPORT_AUTO_OPEN": "false",
    "AGENT_MAX_STEPS": "12", "AGENT_AUTO_APPROVE": "false", "AGENT_SHOW_RESULTS": "true",
}
# Settings with a default aren't asked for when they're absent from .env
# (the wizard's --all walk-through still offers them)
SKIP_WHEN_ABSENT = {"INTERSIGHT_BASE_URL", "ACI_WRITE_MODE", "ACI_DRY_RUN", "ACI_WRITE_TENANT_PREFIX", "REPORT_BROWSER"}
LINE = re.compile(r"^(?P<key>[A-Z][A-Z0-9_]*)=(?P<rest>.*)$")


# --------------------------------------------------------------------------
# reading and writing .env without disturbing it
# --------------------------------------------------------------------------

def _split(rest: str) -> tuple[str, str]:
    """'value   # comment' -> ('value', '   # comment'). Quotes protect a '#'."""
    rest = rest.rstrip("\n")
    if rest[:1] in ("'", '"'):
        q = rest[0]
        i = 1
        while i < len(rest):
            if rest[i] == "\\":
                i += 2
                continue
            if rest[i] == q:
                return rest[:i + 1], rest[i + 1:]
            i += 1
        return rest, ""
    m = re.search(r"\s+#", rest)
    return (rest[:m.start()], rest[m.start():]) if m else (rest, "")


def _unquote(v: str) -> str:
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] == "'":
        return v[1:-1].replace("\\'", "'").replace("\\\\", "\\")
    if len(v) >= 2 and v[0] == v[-1] == '"':
        return v[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    return v


def _quote(v: str) -> str:
    """Quote only when needed. Single quotes, because python-dotenv reads
    "C:\\temp" in double quotes as a tab."""
    if v == "" or not re.search(r"[\s#'\"]", v):
        return v
    return "'" + v.replace("\\", "\\\\").replace("'", "\\'") + "'"


def read_values(lines: list[str]) -> dict[str, str]:
    out = {}
    for line in lines:
        m = LINE.match(line)
        if m:
            out[m["key"]] = _unquote(_split(m["rest"])[0])
    return out


def set_value(lines: list[str], key: str, value: str) -> None:
    new = _quote(value)
    for i, line in enumerate(lines):
        m = LINE.match(line)
        if m and m["key"] == key:
            old, comment = _split(m["rest"])
            if comment:  # keep the comment in the same column when there's room
                width = len(key) + 1 + len(old) + (len(comment) - len(comment.lstrip()))
                head = f"{key}={new}"
                comment = " " * max(1, width - len(head)) + comment.lstrip()
                lines[i] = head + comment + "\n"
            else:
                lines[i] = f"{key}={new}\n"
            return
    lines.append(f"{key}={new}\n")


def tidy(lines: list[str]) -> list[str]:
    """Drop lines that only repeat a built-in default. Edits `lines` in place and
    returns the names removed."""
    removed, kept = [], []
    values = read_values(lines)
    basic = basic_credential_set(values)
    for line in lines:
        m = LINE.match(line)
        if m and m["key"] in BUILT_IN_DEFAULTS and \
                _unquote(_split(m["rest"])[0]) == BUILT_IN_DEFAULTS[m["key"]]:
            removed.append(m["key"])
            continue
        # with the one Basic value set, an unfilled client id / secret is just clutter
        if m and basic and m["key"] in CLIENT_KEYS and is_unset(values.get(m["key"])):
            removed.append(m["key"])
            continue
        kept.append(line)
    if removed:
        # a "# ---- Section ----" header with nothing left under it goes too
        tidy_lines = []
        for i, line in enumerate(kept):
            if line.startswith("# ----"):
                rest = next((l for l in kept[i + 1:] if l.strip()), None)
                if rest is None or rest.startswith("# ----"):
                    continue
            tidy_lines.append(line)
        while tidy_lines and not tidy_lines[-1].strip():
            tidy_lines.pop()
        kept = [l for j, l in enumerate(tidy_lines)
                if l.strip() or j == 0 or tidy_lines[j - 1].strip()]   # no double blank lines
        if kept and not kept[-1].endswith("\n"):
            kept[-1] += "\n"
    lines[:] = kept
    return removed


def add_missing(lines: list[str]) -> list[str]:
    """Copy settings that .env.example has and .env doesn't, with their comments."""
    have = set(read_values(lines))
    if basic_credential_set(read_values(lines)):
        have |= CLIENT_KEYS            # not needed; don't bring the placeholders back
    example = EXAMPLE.read_text(encoding="utf-8").splitlines(keepends=True)
    added, block = [], []
    for line in example:
        if line.startswith("# ----"):
            block = [line]
            continue
        m = LINE.match(line)
        if m and m["key"] not in have:
            if block:
                added.append("\n")
                added.extend(block)
                block = []
            added.append(line)
    if added:
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        lines.extend(added)
    return [LINE.match(l)["key"] for l in added if LINE.match(l)]


# --------------------------------------------------------------------------
# asking
# --------------------------------------------------------------------------

def is_unset(v: str | None) -> bool:
    return v is None or "CHANGE-ME" in v


def mask(v: str) -> str:
    if is_unset(v) or not v:
        return "not set"
    return "set (…" + v[-4:] + ")" if len(v) > 6 else "set"


def tidy_url(v: str) -> str:
    v = v.strip().rstrip("/")
    if v and "://" not in v:
        v = "https://" + v
    return v


def ask_value(key, label, help_text, kind, current, ask=input, ask_secret=getpass.getpass):
    """Returns the new value, or None to keep the current one."""
    keep = not is_unset(current)
    shown = mask(current) if kind == "secret" else (current if keep else "not set")
    print(f"\n{label}  [{key}]")
    if help_text:
        print(f"  {help_text}")
    print(f"  current: {shown}")
    while True:
        prompt = "  new value" + (" (Enter keeps current)" if keep else "") + ": "
        if kind.startswith("choice:"):
            options = kind.split(":", 1)[1].split("/")
            prompt = f"  {' / '.join(options)}" + (" (Enter keeps current)" if keep else "") + ": "
        try:
            raw = (ask_secret(prompt) if kind == "secret" else ask(prompt)).strip()
        except (EOFError, KeyboardInterrupt):
            raise KeyboardInterrupt
        if not raw:
            if keep or key in OPTIONAL:
                return None
            print("  This one is needed. Type a value (Ctrl+C stops and saves what you've entered so far).")
            continue
        if kind == "url":
            raw = tidy_url(raw)
            if not re.match(r"^https?://[^\s/]+", raw):
                print("  That doesn't look like an address. Example: https://10.10.10.10")
                continue
            print(f"  -> {raw}")
        if kind.startswith("choice:") and raw not in kind.split(":", 1)[1].split("/"):
            print(f"  Choose one of: {kind.split(':', 1)[1].replace('/', ', ')}")
            continue
        if kind == "secret":
            again = ask_secret("  type it again to confirm: ").strip()
            if again != raw:
                print("  They don't match. Try again.")
                continue
            # Hidden input can't be checked by eye, so say how much arrived (never the value)
            print(f"  -> {len(raw)} characters received" +
                  ("  (that is very short; if you pasted it, try again or edit .env with: code .env)"
                   if len(raw) < 8 else ""))
        return raw


def key_path(value: str) -> Path:
    """A relative path (keys\\intersight.pem) is relative to the repo folder, so the
    key sits inside the clone and shows in VS Code. Absolute paths are used as they are."""
    p = Path(value.strip().strip('"').strip("'"))
    return p if p.is_absolute() else ROOT / p


def offer_key_file(path_str: str, ask=input, confirm: bool = True) -> None:
    """If the Intersight .pem doesn't exist, offer to create it from pasted text."""
    if not path_str or is_unset(path_str):
        return
    path = key_path(path_str)
    if path.exists():
        print(f"  key file found: {path}")
        return
    if confirm and ask(f"  {path} doesn't exist. Paste the secret key now and save it there? y/n: "
                       ).strip().lower() != "y":
        print("  Skipped. Put the key there before testing Intersight.")
        return
    print("  Paste the whole key, from -----BEGIN to -----END ... -----, then press Enter:")
    lines = []
    while True:
        line = ask("")
        lines.append(line.rstrip())
        if line.strip().startswith("-----END"):
            break
        if len(lines) > 200:
            print("  That's longer than a key. Stopped without saving.")
            return
    text = "\n".join(l for l in lines if l) + "\n"
    if "-----BEGIN" not in text:
        print("  No -----BEGIN line found. Not saved.")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="ascii", errors="ignore")
    print(f"  Saved {path}")


def import_credentials(lines: list[str], source: str) -> list[str]:
    """Copy values from a credentials file (the same KEY=VALUE lines as .env, plus an
    optional pasted Intersight key block) into .env. Prints key names, never values.
    Only settings the wizard knows are imported; empty and CHANGE-ME values are skipped.
    Returns the names that were set."""
    path = Path(source.strip().strip('"'))
    if not path.exists():
        print(f"Credentials file not found: {path}")
        return []
    allowed = {f[0]: f[3] for _, fs in FIELDS for f in fs}
    applied, ignored, key_block, in_key = [], [], [], False
    for raw in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = raw.strip()
        if line.startswith("-----BEGIN"):
            in_key = True
        if in_key:
            key_block.append(line)
            if line.startswith("-----END"):
                in_key = False
            continue
        m = LINE.match(line)
        if not m:
            continue
        key, value = m["key"], _unquote(_split(m["rest"])[0]).strip()
        if key not in allowed:
            ignored.append(key)
        elif value and "CHANGE-ME" not in value:
            if allowed[key] == "url":
                value = tidy_url(value)
            set_value(lines, key, value)
            applied.append(key)
            note = f" ({len(value)} characters)" if allowed[key] == "secret" else ""
            print(f"  from file: {key}{note}")
    if key_block:
        target = key_path(read_values(lines).get("INTERSIGHT_SECRET_KEY_FILE") or "keys\\intersight.pem")
        if target.exists():
            print(f"  Intersight key file already exists: {target}")
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("\n".join(key_block) + "\n", encoding="ascii", errors="ignore")
            print(f"  from file: Intersight secret key saved to {target}")
            applied.append("INTERSIGHT_SECRET_KEY_FILE")
    if ignored:
        print(f"  not .env settings, skipped: {', '.join(ignored)}")
    if not applied:
        print("  The file had no values to import.")
    return applied


SECTION_NAMES = {"ai": "AI model", "model": "AI model", "llm": "AI model",
                 "intersight": "Intersight", "aci": "ACI", "apic": "ACI",
                 "nd": "Nexus Dashboard", "nexus": "Nexus Dashboard"}


def sections_from(names: list[str]) -> tuple[list[str], list[str]]:
    """['ai', 'nd'] -> (['AI model', 'Nexus Dashboard'], unknown names)."""
    found, unknown = [], []
    for n in names:
        sec = SECTION_NAMES.get(n.lower())
        if sec is None:
            unknown.append(n)
        elif sec not in found:
            found.append(sec)
    return found, unknown


def run(all_fields: bool = False, ask=input, ask_secret=getpass.getpass,
        only: list[str] | None = None, import_from: str | None = None) -> list[str]:
    """Returns the keys that changed. only=["Intersight"] walks through just that
    system's settings (Enter keeps each current value). import_from is a credentials
    file whose values are copied into .env first."""
    if not ENV.exists():
        shutil.copyfile(EXAMPLE, ENV)
        print("Created .env from .env.example.")
    lines = ENV.read_text(encoding="utf-8").splitlines(keepends=True)
    added = add_missing(lines)
    if added:
        print(f"Added {len(added)} new setting(s) from .env.example: {', '.join(added)}")
    imported = []
    if import_from:
        print(f"Importing from {import_from}:")
        imported = import_credentials(lines, import_from)
    removed = tidy(lines)
    if removed:
        print(f"Removed {len(removed)} unneeded setting(s) (built-in defaults, or unused placeholders): {', '.join(removed)}")
    values = read_values(lines)

    every = [(sec, f) for sec, fields in FIELDS for f in fields if not only or sec in only]
    all_fields = all_fields or bool(only)
    todo = every if all_fields else [(sec, f) for sec, f in every if is_unset(values.get(f[0]))
                                     and not (f[0] in SKIP_WHEN_ABSENT and f[0] not in values)
                                     and not (f[0] in CLIENT_KEYS and basic_credential_set(values))]
    if todo:
        print(f"\n{len(todo)} setting(s) to fill in. Ctrl+C stops and keeps what you've entered.")
    else:
        print("Every setting is filled in. (Use --all, or menu s → all, to review or change them.)")
    changed, section = list(added) + imported, None
    try:
        for sec, (key, label, help_text, kind) in todo:
            if key in CLIENT_KEYS and basic_credential_set(values):
                continue                      # the one Basic value covers both
            if sec != section:
                section = sec
                print(f"\n=== {sec} ===")
            new = ask_value(key, label, help_text, kind, values.get(key), ask, ask_secret)
            if new is not None:
                set_value(lines, key, new)
                values[key] = new
                changed.append(key)
        if (not only or "Intersight" in only) and _check_key_file(lines, values, ask, ask_secret):
            changed.append("INTERSIGHT_SECRET_KEY_FILE")
    except KeyboardInterrupt:
        print("\nStopped.")
    if changed or removed:
        ENV.write_text("".join(lines), encoding="utf-8")
        print(f"\nSaved .env ({len(changed) + len(removed)} change(s)).")
    elif todo:
        print("\nNothing changed.")
    left = [f[0] for _, fs in FIELDS for f in fs if is_unset(values.get(f[0])) and f[0] not in OPTIONAL
            and not (f[0] in CLIENT_KEYS and basic_credential_set(values))]
    if left:
        print(f"Still to fill in: {', '.join(left)}")
    return changed


def _check_key_file(lines, values, ask, ask_secret) -> bool:
    """The key file path has a default, so it's never CHANGE-ME, but the file may
    not exist yet. Offer to paste the key or change the path. True if the path changed."""
    path = values.get("INTERSIGHT_SECRET_KEY_FILE", "")
    if not path or is_unset(path) or key_path(path).exists():
        return False
    print(f"\n=== Intersight key file ===\n  {key_path(path)} doesn't exist yet.")
    choice = ask("  p = paste the key and save it there, c = change the path, Enter = skip: ").strip().lower()
    if choice == "p":
        offer_key_file(path, ask, confirm=False)
    elif choice == "c":
        new = ask_value("INTERSIGHT_SECRET_KEY_FILE", "Intersight secret key file",
                        "full path to the .pem file", "path", path, ask, ask_secret)
        if new:
            set_value(lines, "INTERSIGHT_SECRET_KEY_FILE", new)
            values["INTERSIGHT_SECRET_KEY_FILE"] = new
            if not key_path(new).exists():
                offer_key_file(new, ask)
            return True
    return False


def basic_credential_set(values: dict[str, str]) -> bool:
    """True when LLM_BASIC_AUTH holds a real value, so the client id and secret aren't needed."""
    return not is_unset(values.get("LLM_BASIC_AUTH")) and bool((values.get("LLM_BASIC_AUTH") or "").strip())


def unset_keys() -> list[str]:
    """Settings still holding CHANGE-ME (used by the menu at start-up)."""
    if not ENV.exists():
        return ["(no .env)"]
    values = read_values(ENV.read_text(encoding="utf-8").splitlines())
    return [k for k, v in values.items() if "CHANGE-ME" in v
            and k not in IGNORED_WHEN_UNSET
            and not (k in CLIENT_KEYS and basic_credential_set(values))]


def cli(argv: list[str]) -> None:
    """Shared by `python scripts/env_setup.py ...` and `.\\lab.cmd setup ...`."""
    args, source = list(argv), None
    if "--from" in args:
        i = args.index("--from")
        if i + 1 >= len(args):
            sys.exit("--from needs the path of the credentials file")
        source = args[i + 1]
        del args[i:i + 2]
    names, unknown = sections_from([a for a in args if not a.startswith("--")])
    if unknown:
        sys.exit(f"Unknown system: {', '.join(unknown)}. Use: ai, intersight, aci, nd")
    run(all_fields="--all" in args, only=names or None, import_from=source)


if __name__ == "__main__":
    cli(sys.argv[1:])
