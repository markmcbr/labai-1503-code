"""
lab_ui.py - the setup checklist as a web page, for people doing the lab. A prototype.

    .\\lab.cmd ui                   # Podman (or Docker) if there is one, else plain Python
    python scripts/lab_ui.py --no-container   # plain Python, no container
    python scripts/lab_ui.py --serve          # serve now (this is what runs inside the container)

It shows the same steps as the terminal checklist (lab_setup_core.py), with a status badge
per step and a Run button. The two values you type yourself, the ACI password and the
Nexus Dashboard API key, go into password fields and are written to .env. The page never
shows a value, and the server never echoes or logs one.

Only the standard library is used, so the container stays small. The page is for this
computer only: the server listens on localhost, checks the Host header, and every change
needs a token that only the page itself has.

Use one front end at a time. The terminal checklist and this page share the same
state files, but a container's process numbers mean nothing to the host, so each can
only follow a bootstrap that the same side started.
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lab_setup_core as core  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
IMAGE = "labai-1503-ui"
CONTAINER = "labai-1503-ui"
TOKEN = secrets.token_urlsafe(16)
LOCAL_HOSTS = {"localhost", "127.0.0.1", "[::1]", "::1"}

_lock = threading.Lock()
_running: dict[str, threading.Thread] = {}
_last: dict[str, core.Status] = {}      # what the last Run of each step said


# --------------------------------------------------------------------------
# what the page asks for
# --------------------------------------------------------------------------

def steps_json() -> list[dict]:
    out = []
    for step in core.steps():
        st = step.status()
        with _lock:
            busy = step.id in _running and _running[step.id].is_alive()
            last = _last.get(step.id)
        out.append({
            "id": step.id, "title": step.title, "how": step.how, "manual": step.manual,
            "env_key": step.env_key,
            "state": core.RUNNING if busy else st.state,
            "detail": "Working..." if busy else st.detail,
            "message": {"state": last.state, "detail": last.detail, "lines": last.lines} if last and not busy else None,
        })
    return out


def run_step(step_id: str) -> tuple[int, dict]:
    step = next((s for s in core.steps() if s.id == step_id), None)
    if step is None:
        return 404, {"error": "No such step"}
    with _lock:
        if step_id in _running and _running[step_id].is_alive():
            return 409, {"error": "That step is already running"}

        def work():
            try:
                result = step.action()
            except Exception as e:      # shown on the page; never include values
                result = core.Status(core.FAILED, f"{type(e).__name__}: {str(e)[:200]}")
            with _lock:
                _last[step_id] = result

        t = threading.Thread(target=work, daemon=True)
        _running[step_id] = t
        t.start()
    return 202, {"started": step_id}


def save_value(body: dict) -> tuple[int, dict]:
    try:
        count = core.set_env_value(str(body.get("key", "")), str(body.get("value", "")))
    except ValueError as e:
        return 400, {"error": str(e)}
    return 200, {"saved": body["key"], "characters": count}      # never the value


# --------------------------------------------------------------------------
# the server
# --------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    server_version = "LabSetup"

    def log_message(self, *args):        # request lines stay out of the terminal and the logs
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, data) -> None:
        self._send(code, json.dumps(data).encode("utf-8"), "application/json")

    def _host_ok(self) -> bool:
        """Only answer requests addressed to localhost, so a web page on another name
        (DNS rebinding) cannot talk to this server."""
        host = self.headers.get("Host") or ""
        if host.startswith("["):
            name = host[:host.find("]") + 1]
        else:
            name = host.rsplit(":", 1)[0] if ":" in host else host
        return name.lower() in LOCAL_HOSTS

    def _guard(self, post: bool) -> bool:
        if not self._host_ok():
            self._json(403, {"error": "Open this page from the same computer, at http://localhost"})
            return False
        if post and self.headers.get("X-Lab-Token") != TOKEN:
            self._json(403, {"error": "Missing or wrong token. Reload the page"})
            return False
        return True

    def do_GET(self):
        if not self._guard(False):
            return
        if self.path in ("/", "/index.html"):
            self._send(200, INDEX_HTML.replace("__TOKEN__", TOKEN).encode("utf-8"), "text/html; charset=utf-8")
        elif self.path == "/api/steps":
            self._json(200, steps_json())
        else:
            self._json(404, {"error": "Not found"})

    def do_POST(self):
        if not self._guard(True):
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length > 10_000:
            return self._json(413, {"error": "Too large"})
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return self._json(400, {"error": "Not JSON"})
        parts = self.path.strip("/").split("/")
        if parts == ["api", "env"]:
            code, data = save_value(body)
        elif len(parts) == 4 and parts[:2] == ["api", "steps"] and parts[3] == "run":
            code, data = run_step(parts[2])
        else:
            code, data = 404, {"error": "Not found"}
        self._json(code, data)


def serve(host: str | None = None, port: int | None = None) -> None:
    host = host or os.environ.get("LAB_UI_HOST", "127.0.0.1")
    port = port or int(os.environ.get("LAB_UI_PORT", "8080"))
    server = ThreadingHTTPServer((host, port), Handler)
    # inside the container the published port differs from 8080, so the launcher passes the real address
    print(f"Lab setup page is ready: {os.environ.get('LAB_UI_URL') or f'http://localhost:{port}'}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


# --------------------------------------------------------------------------
# starting it: in a container when there is one
# --------------------------------------------------------------------------

def container_cli() -> str | None:
    return shutil.which("podman") or shutil.which("docker")


def container_works(cli: str) -> bool:
    """Is the runtime usable, not just installed? On Windows, Podman needs a WSL2 virtual
    machine; without one, `podman info` fails (for example "wsl.exe -l --quiet failed")."""
    try:
        return subprocess.run([cli, "info"], capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _wait_ready(port: int, seconds: int = 90) -> float | None:
    start = time.time()
    while time.time() - start < seconds:
        try:
            urllib.request.urlopen(f"http://localhost:{port}/api/steps", timeout=2).read()
            return time.time() - start
        except urllib.error.HTTPError:           # it answered, which is all this checks
            return time.time() - start
        except OSError:
            time.sleep(0.5)
    return None


def launch(port: int = 8080, no_container: bool = False, rebuild: bool = False, open_browser: bool = True) -> int:
    cli = None if no_container else container_cli()
    if open_browser:
        def opener():
            took = _wait_ready(port)
            if took is not None:
                print(f"Ready in {took:.1f} seconds. Opening http://localhost:{port}", flush=True)
                webbrowser.open(f"http://localhost:{port}")
        threading.Thread(target=opener, daemon=True).start()
    if cli and not container_works(cli):
        print(f"{Path(cli).stem} is installed but not working (on Windows it needs WSL2 and a machine). "
              "Running the page directly with Python instead.")
        cli = None
    elif not cli and not no_container:
        print("No Podman or Docker found, so the page runs directly with Python.")
    if not cli:
        serve(port=port)
        return 0
    name = Path(cli).stem
    have = subprocess.run([cli, "image", "inspect", IMAGE], capture_output=True).returncode == 0
    if rebuild or not have:
        print(f"Building the {IMAGE} image with {name} (once; needs the internet)...", flush=True)
        built = subprocess.call([cli, "build", "-t", IMAGE, "-f", str(ROOT / "ui" / "Containerfile"), str(ROOT / "ui")])
        if built != 0:
            print("The image did not build. Run with --no-container to use plain Python.")
            return built
    subprocess.call([cli, "rm", "-f", CONTAINER], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print(f"Starting {name} container {CONTAINER}. Press Ctrl+C to stop it.", flush=True)
    return subprocess.call([cli, "run", "--rm", "--name", CONTAINER, "-p", f"127.0.0.1:{port}:8080",
                            "-e", "LAB_UI_HOST=0.0.0.0", "-e", f"LAB_UI_URL=http://localhost:{port}", "-v", f"{ROOT}:/app", IMAGE])


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="The lab setup checklist as a web page")
    ap.add_argument("--serve", action="store_true", help="serve in this process (used inside the container)")
    ap.add_argument("--no-container", action="store_true", help="run with Python even if Podman or Docker exists")
    ap.add_argument("--rebuild", action="store_true", help="rebuild the container image first")
    ap.add_argument("--no-browser", action="store_true", help="do not open the page")
    ap.add_argument("--port", type=int, default=8080)
    args = ap.parse_args(argv)
    if args.serve:
        serve(port=args.port)
        return
    sys.exit(launch(args.port, args.no_container, args.rebuild, not args.no_browser))


INDEX_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>AI DC Agent Lab - setup</title>
<style>
 body{font-family:Segoe UI,Arial,sans-serif;margin:2rem auto;max-width:56rem;color:#1b1b1b;padding:0 1rem}
 h1{font-size:1.4rem;margin-bottom:.2rem} .sub{color:#555;margin-bottom:1.5rem}
 .step{border:1px solid #ccd;border-radius:8px;padding:.9rem 1rem;margin-bottom:.8rem}
 .head{display:flex;gap:.8rem;align-items:center} .num{font-weight:700;color:#049fd9}
 .title{font-weight:600;flex:1} .badge{font-size:.75rem;font-weight:700;padding:.15rem .6rem;border-radius:1rem;color:#fff}
 .pending{background:#c89000}.running{background:#049fd9}.done{background:#1f9d55}.failed{background:#c0392b}.blocked{background:#c89000}
 .how{color:#555;font-size:.9rem;margin:.4rem 0}.detail{font-size:.95rem;margin:.3rem 0}
 .row{display:flex;gap:.5rem;margin-top:.5rem} input{flex:1;padding:.4rem;border:1px solid #99a;border-radius:4px}
 button{padding:.4rem 1rem;border:0;border-radius:4px;background:#049fd9;color:#fff;font-weight:600;cursor:pointer}
 button:disabled{background:#9ab;cursor:default} pre{background:#f4f6f8;padding:.6rem;border-radius:4px;overflow:auto;margin:.4rem 0 0}
 .msg{margin-top:.4rem;font-size:.9rem}
</style></head><body>
<h1>AI DC Agent Lab - setup</h1>
<div class="sub">Work down the list. The ACI fabric builds itself in the background while you do the other steps.
This page never shows a password, a key or a token.</div>
<div id="steps"></div>
<script>
const TOKEN = "__TOKEN__";
const nodes = {};
async function api(path, body) {
  const opts = body === undefined ? {headers: {"X-Lab-Token": TOKEN}}
    : {method: "POST", headers: {"X-Lab-Token": TOKEN, "Content-Type": "application/json"}, body: JSON.stringify(body)};
  const r = await fetch(path, opts);
  return {ok: r.ok, data: await r.json()};
}
function make(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text) e.textContent = text; return e; }
function build(s, i) {
  const box = make("div", "step"), head = make("div", "head");
  const n = {box, badge: make("span", "badge"), detail: make("div", "detail"), msg: make("div", "msg"), lines: make("pre")};
  head.append(make("span", "num", String(i + 1)), make("span", "title", s.title + (s.manual ? " (by hand)" : "")), n.badge);
  box.append(head, make("div", "how", s.how), n.detail);
  const row = make("div", "row");
  if (s.env_key) {
    n.input = make("input"); n.input.type = "password"; n.input.autocomplete = "off";
    n.input.placeholder = s.env_key + " (paste the value here)";
    row.append(n.input);
  }
  n.button = make("button", "", s.env_key ? "Save and test" : "Run");
  n.button.onclick = async () => {
    n.button.disabled = true; n.msg.textContent = "";
    if (n.input && n.input.value.trim()) {
      const saved = await api("/api/env", {key: s.env_key, value: n.input.value});
      n.input.value = "";
      if (!saved.ok) { n.msg.textContent = saved.data.error; n.button.disabled = false; return; }
      n.msg.textContent = "Saved to .env (" + saved.data.characters + " characters). Testing...";
    }
    const run = await api("/api/steps/" + s.id + "/run", {});
    if (!run.ok) n.msg.textContent = run.data.error;
    refresh();
  };
  row.append(n.button); box.append(row, n.msg, n.lines);
  nodes[s.id] = n; document.getElementById("steps").append(box);
}
function update(s) {
  const n = nodes[s.id];
  n.badge.textContent = {pending: "TO DO", running: "RUNNING", done: "DONE", failed: "FAILED", blocked: "WAIT"}[s.state] || s.state;
  n.badge.className = "badge " + s.state;
  n.detail.textContent = s.detail;
  n.button.disabled = s.state === "running" && s.id !== "bootstrap" ? true : false;
  if (s.message) {
    if (s.state !== "running") n.msg.textContent = s.message.detail;
    n.lines.textContent = s.message.lines.join("\\n"); n.lines.style.display = s.message.lines.length ? "block" : "none";
  } else n.lines.style.display = "none";
}
async function refresh() {
  const r = await api("/api/steps");
  if (!r.ok) return;
  r.data.forEach((s, i) => { if (!nodes[s.id]) build(s, i); update(s); });
}
refresh(); setInterval(refresh, 3000);
</script></body></html>
"""

if __name__ == "__main__":
    main()
