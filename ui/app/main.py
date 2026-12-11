"""
main.py - starts the lab web page. This is what runs inside the container:

    python -m app.main          (from the ui/ folder; ui/Dockerfile sets that up)

It writes the address to logs/ui-access.txt (readable by this user only) so ./lab.sh can
print it, and serves on port 8080. LAB_UI_ACCESS picks how people get in:

    token (default)  a new random access token on every start; the address contains it
    open             no token: the plain address, http://<address>:8080, works for anyone who
                     can reach the port (the lab's docker-compose.yml sets this)

LAB_UI_HOSTS adds host names, besides IP addresses and LAB_UI_ADDRESS, that open mode accepts.
"""
from __future__ import annotations

import os
import secrets
import sys
from pathlib import Path

import uvicorn

from .server import ROOT, create_app


def access_file() -> Path:
    return ROOT / "logs" / "ui-access.txt"


def main() -> None:
    port = int(os.environ.get("LAB_UI_PORT", "8080"))
    host = os.environ.get("LAB_UI_HOST", "0.0.0.0")
    address = os.environ.get("LAB_UI_ADDRESS", "localhost")       # what the attendee types in the browser
    open_access = os.environ.get("LAB_UI_ACCESS", "token").strip().lower() == "open"
    token = os.environ.get("LAB_UI_TOKEN") or secrets.token_urlsafe(24)
    link = f"http://{address}:{port}" if open_access else f"http://{address}:{port}/?t={token}"
    hosts = [address] + [h.strip() for h in os.environ.get("LAB_UI_HOSTS", "").split(",") if h.strip()]

    path = access_file()
    path.parent.mkdir(exist_ok=True)
    path.unlink(missing_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(link + "\n")
    print(f"Lab page is ready. Open: {link}", flush=True)

    # access_log off: the access link must not end up in a log
    app = create_app(token, open_access=open_access, allowed_hosts=hosts)
    uvicorn.run(app, host=host, port=port, access_log=False, log_level="warning")


if __name__ == "__main__":
    sys.exit(main())
