"""
server.py - the lab web page: setup checklist, agent chat, fabric status, audit log.

    ./lab.sh ui            starts it in a container and prints the address
    python -m app.main     what runs inside the container (see ui/Dockerfile)

How it is protected (the port is reachable from the lab network). Two ways in, set by
LAB_UI_ACCESS (see main.py):
  - "token" (the safe default): every start makes a new random access token. The address that
    is printed contains it. Opening that address sets a cookie (HttpOnly, SameSite=Strict);
    everything else needs that cookie: the page, the API, and the chat socket.
  - "open" (what the lab's docker-compose.yml sets): no token, so the plain address works.
    Anyone who can reach the port can use the page. It still refuses requests that arrive
    under a name other than an IP address or the VM's own address, so a web page on another
    site cannot reach it through a name it controls (DNS rebinding).
  - Either way, anything that changes something (POST, and the chat socket) must come from this
    same site: the Origin header has to match the Host header.
  - Write tools for ACI wait for an Approve click that the server checks (agent_session.py).
  - Reports (reports/*.html and *.pdf) are the only files served from disk, by plain name, and
    each is sent with a policy that stops anything inside it from running or making requests.
  - Secrets are never sent to the browser or logged. Only APIC_PASSWORD and ND_API_KEY
    can be set from the page, and the reply says how many characters were saved.
"""
from __future__ import annotations

import asyncio
import ipaddress
import re
import secrets
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "scripts", ROOT / "agent"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import core as agent_core  # noqa: E402  (agent/core.py: the agent loop)
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect  # noqa: E402
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from pydantic import BaseModel, Field  # noqa: E402

from .agent_session import AgentSession  # noqa: E402
from .setup_api import SetupJobs, fabric  # noqa: E402

STATIC = Path(__file__).resolve().parent / "static"
COOKIE = "lab_token"

# The reports the agent builds (Lab 06). Only plain file names ending in .html or .pdf are listed or
# served: no folders, no dot files such as .snapshots or .dashboard.json, nothing else in the folder.
REPORTS = ROOT / "reports"
REPORT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\.(html|pdf)")
# A report is shown on its own, with nothing it contains able to run: no script, no requests,
# and 'sandbox' gives it a separate identity so it cannot use the page's API.
REPORT_HEADERS = {
    "html": {"Content-Security-Policy": ("default-src 'none'; style-src 'unsafe-inline'; img-src data:; "
                                         "font-src data:; sandbox; frame-ancestors 'none'")},
    "pdf": {"Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
            "Content-Disposition": "attachment"},
}

SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    # scripts and styles only from this site; the chat socket is same-site ws
    "Content-Security-Policy": ("default-src 'self'; connect-src 'self' ws: wss:; img-src 'self' data:; "
                                "frame-ancestors 'none'"),
}

NEED_LINK = """<!doctype html><meta charset="utf-8"><title>AI DC Agent Lab</title>
<body style="font-family:sans-serif;max-width:40em;margin:3em auto">
<h2>Open the link from the terminal</h2>
<p>This page needs the access link that <code>./lab.sh ui</code> prints on the lab VM.
The link has a code in it that changes each time the page is started.</p></body>"""


WRONG_ADDRESS = """<!doctype html><meta charset="utf-8"><title>AI DC Agent Lab</title>
<body style="font-family:sans-serif;max-width:40em;margin:3em auto">
<h2>Open this page by the lab VM's IP address</h2>
<p>For example <code>http://198.18.134.51:8080</code>. Other names are refused on purpose.</p></body>"""


class EnvValue(BaseModel):
    key: str = Field(max_length=64)
    value: str = Field(max_length=4000)


def default_agent_factory(approver):
    agent_core.refresh_env()          # the setup steps change .env while this server runs
    return agent_core.Agent(None, approver=approver)


def create_app(token: str | None = None, agent_factory=None, approval_timeout: float = 300.0,
               open_access: bool = False, allowed_hosts=()) -> FastAPI:
    """open_access=True: no token, the plain address works (see the top of this file).
    allowed_hosts: names, besides IP addresses and localhost, that open mode accepts."""
    token = token or secrets.token_urlsafe(24)
    names = {h.lower() for h in allowed_hosts if h} | {"localhost"}
    session = AgentSession(agent_factory or default_agent_factory, approval_timeout)
    jobs = SetupJobs()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        await session.shutdown()

    app = FastAPI(title="AI DC Agent Lab", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.token, app.state.session, app.state.jobs = token, session, jobs

    # ---- who may talk to this server ------------------------------------

    def token_ok(value: str | None) -> bool:
        return bool(value) and secrets.compare_digest(value.encode(), token.encode())

    def same_site(headers) -> bool:
        """The Origin must be this very server. Browsers always send it on POST and WebSocket
        requests; a request without one is refused."""
        origin = headers.get("origin")
        host = headers.get("host")
        return bool(origin and host) and urlparse(origin).netloc.lower() == host.lower()

    def host_ok(headers) -> bool:
        """Open mode only. An IP address is always fine; a name must be one we expect. This stops a
        web page on another site from reaching the VM through a name it controls (DNS rebinding)."""
        name = (urlparse("//" + (headers.get("host") or "")).hostname or "").lower()
        try:
            ipaddress.ip_address(name)
            return True
        except ValueError:
            return name in names

    def require_user(request: Request) -> None:
        if not open_access and not token_ok(request.cookies.get(COOKIE)):
            raise HTTPException(401, "Open the access link printed by ./lab.sh ui")

    def require_post(request: Request) -> None:
        require_user(request)
        if not same_site(request.headers):
            raise HTTPException(403, "Request did not come from this page")

    @app.middleware("http")
    async def add_headers(request: Request, call_next):
        if open_access and not host_ok(request.headers):
            response = HTMLResponse(WRONG_ADDRESS, status_code=403)
        else:
            response = await call_next(request)
        for k, v in SECURITY_HEADERS.items():
            response.headers.setdefault(k, v)        # a route may set its own (reports do)
        return response

    # ---- the page ---------------------------------------------------------

    @app.get("/", include_in_schema=False)
    async def index(request: Request, t: str | None = None):
        if open_access:                                        # no token: an old ?t= link just opens the page
            return FileResponse(STATIC / "index.html", media_type="text/html")
        if t is not None:                                      # arriving from the printed link
            if not token_ok(t):
                return HTMLResponse(NEED_LINK, status_code=401)
            response = RedirectResponse("/", status_code=303)
            response.set_cookie(COOKIE, token, httponly=True, samesite="strict", path="/")
            return response
        if not token_ok(request.cookies.get(COOKIE)):
            return HTMLResponse(NEED_LINK, status_code=401)
        return FileResponse(STATIC / "index.html", media_type="text/html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    # ---- setup ---------------------------------------------------------------

    @app.get("/api/steps")
    async def get_steps(request: Request):
        require_user(request)
        return await asyncio.to_thread(jobs.steps)

    @app.post("/api/steps/{step_id}/run")
    async def run_step(step_id: str, request: Request):
        require_post(request)
        code, data = jobs.run(step_id)
        return JSONResponse(data, status_code=code)

    @app.post("/api/env")
    async def save_env(body: EnvValue, request: Request):
        require_post(request)
        code, data = jobs.save(body.key, body.value)
        return JSONResponse(data, status_code=code)

    @app.get("/api/fabric")
    async def get_fabric(request: Request):
        require_user(request)
        return await asyncio.to_thread(fabric)

    # ---- reports -------------------------------------------------------------

    def report_files() -> list[dict]:
        rows = []
        if REPORTS.is_dir():
            for p in REPORTS.iterdir():
                if REPORT_NAME.fullmatch(p.name) and p.is_file() and not p.is_symlink():
                    st = p.stat()
                    rows.append({"name": p.name, "kind": p.suffix[1:], "size": st.st_size, "modified": st.st_mtime})
        return sorted(rows, key=lambda r: r["modified"], reverse=True)

    @app.get("/api/reports")
    async def get_reports(request: Request):
        require_user(request)
        return await asyncio.to_thread(report_files)

    @app.get("/reports/{name}", include_in_schema=False)
    async def get_report(name: str, request: Request):
        require_user(request)
        path = REPORTS / name
        if not REPORT_NAME.fullmatch(name) or path.is_symlink() or not path.is_file():
            raise HTTPException(404, "No such report")
        kind = path.suffix[1:]
        return FileResponse(path, media_type="text/html" if kind == "html" else "application/pdf",
                            headers=REPORT_HEADERS[kind])

    # ---- agent -----------------------------------------------------------------

    @app.get("/api/audit")
    async def get_audit(request: Request):
        require_user(request)
        return agent_core.read_audit(200)

    @app.websocket("/ws/agent")
    async def agent_socket(ws: WebSocket):
        allowed = (host_ok(ws.headers) if open_access else token_ok(ws.cookies.get(COOKIE)))
        if not allowed or not same_site(ws.headers):
            await ws.close(code=1008)                          # refused before the handshake finishes
            return
        await ws.accept()
        await session.attach(ws)
        try:
            while True:
                try:
                    msg = await ws.receive_json()
                except ValueError:
                    await ws.send_json({"type": "notice", "text": "That message was not understood."})
                    continue
                if isinstance(msg, dict):
                    await session.handle(ws, msg)
        except WebSocketDisconnect:
            pass
        finally:
            session.detach(ws)

    return app
