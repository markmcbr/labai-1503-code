"""
server.py - the lab web page: setup checklist, agent chat, fabric status, audit log.

    ./lab.sh ui            starts it in a container and prints the address
    python -m app.main     what runs inside the container (see ui/Dockerfile)

How it is protected (the port is reachable from the lab network):
  - Every start makes a new random access token. The address that is printed contains it.
    Opening that address sets a cookie (HttpOnly, SameSite=Strict); everything else needs
    that cookie: the page, the API, and the chat socket.
  - Anything that changes something (POST, and the chat socket) must also come from this
    same site: the Origin header has to match the Host header.
  - Write tools for ACI wait for an Approve click that the server checks (agent_session.py).
  - Secrets are never sent to the browser or logged. Only APIC_PASSWORD and ND_API_KEY
    can be set from the page, and the reply says how many characters were saved.
"""
from __future__ import annotations

import asyncio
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


class EnvValue(BaseModel):
    key: str = Field(max_length=64)
    value: str = Field(max_length=4000)


def default_agent_factory(approver):
    agent_core.refresh_env()          # the setup steps change .env while this server runs
    return agent_core.Agent(None, approver=approver)


def create_app(token: str | None = None, agent_factory=None, approval_timeout: float = 300.0) -> FastAPI:
    token = token or secrets.token_urlsafe(24)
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

    def require_user(request: Request) -> None:
        if not token_ok(request.cookies.get(COOKIE)):
            raise HTTPException(401, "Open the access link printed by ./lab.sh ui")

    def require_post(request: Request) -> None:
        require_user(request)
        if not same_site(request.headers):
            raise HTTPException(403, "Request did not come from this page")

    @app.middleware("http")
    async def add_headers(request: Request, call_next):
        response = await call_next(request)
        for k, v in SECURITY_HEADERS.items():
            response.headers[k] = v
        return response

    # ---- the page ---------------------------------------------------------

    @app.get("/", include_in_schema=False)
    async def index(request: Request, t: str | None = None):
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

    # ---- agent -----------------------------------------------------------------

    @app.get("/api/audit")
    async def get_audit(request: Request):
        require_user(request)
        return agent_core.read_audit(200)

    @app.websocket("/ws/agent")
    async def agent_socket(ws: WebSocket):
        if not token_ok(ws.cookies.get(COOKIE)) or not same_site(ws.headers):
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
