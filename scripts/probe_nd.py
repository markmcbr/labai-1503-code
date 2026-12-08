"""
probe_nd.py - find out why Nexus Dashboard's MCP endpoint answers with an HTTP error.

    python scripts/probe_nd.py

Sends the first MCP request ("initialize") to ND's /api/v1/mcp a few different
ways and prints the status and the start of the reply for each. The lab check
only shows "400 Bad Request"; ND's reply body usually says what it didn't like.

Never prints the API key. Read-only: "initialize" and a GET change nothing.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

BASE = os.getenv("ND_URL", "").strip().rstrip("/")
KEY = os.getenv("ND_API_KEY", "").strip()
USER = os.getenv("ND_USER", "").strip()
VERIFY = os.getenv("ND_VERIFY_TLS", "false").lower() == "true"
URL = BASE + "/api/v1/mcp"


def initialize(version: str) -> dict:
    return {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": version, "capabilities": {},
                       "clientInfo": {"name": "probe_nd", "version": "1"}}}


def show(label: str, call) -> None:
    try:
        r = call()
        body = r.text.replace(KEY, "***") if KEY else r.text
        body = " ".join(body.split())[:260]
        sess = " (session id returned)" if r.headers.get("mcp-session-id") else ""
        print(f"\n{label}\n  HTTP {r.status_code}  {r.headers.get('content-type', '')}{sess}\n  {body or '(empty body)'}")
    except httpx.HTTPError as e:
        print(f"\n{label}\n  FAILED  {type(e).__name__}: {str(e)[:200]}")


def main() -> int:
    problems = [n for n, v in (("ND_URL", BASE), ("ND_API_KEY", KEY), ("ND_USER", USER)) if not v or "CHANGE-ME" in v]
    if problems:
        print("Not set in .env: " + ", ".join(problems) + "  (run .\\lab.cmd setup)")
        return 1
    print(f"ND endpoint: {URL}")
    print(f"ND_USER: {USER}    ND_API_KEY: set, {len(KEY)} characters    verify TLS: {VERIFY}")

    base_headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    auth = {"X-Nd-Apikey": KEY, "X-Nd-Username": USER}

    with httpx.Client(verify=VERIFY, timeout=30, follow_redirects=True) as c:
        for version in ("2025-06-18", "2025-03-26", "2024-11-05"):
            show(f"1. initialize, protocolVersion {version}, with API key and username",
                 lambda v=version: c.post(URL, headers={**base_headers, **auth}, content=json.dumps(initialize(v))))
        show("2. initialize without X-Nd-Username",
             lambda: c.post(URL, headers={**base_headers, "X-Nd-Apikey": KEY}, content=json.dumps(initialize("2025-06-18"))))
        show("3. initialize with Accept: application/json only",
             lambda: c.post(URL, headers={"Content-Type": "application/json", "Accept": "application/json", **auth},
                            content=json.dumps(initialize("2025-06-18"))))
        show("4. initialize with no credentials (expect 401 or 403 if the URL is right)",
             lambda: c.post(URL, headers=base_headers, content=json.dumps(initialize("2025-06-18"))))
        show("5. GET on the same URL", lambda: c.get(URL, headers={"Accept": "text/event-stream", **auth}))

    print("\nHow to read this:")
    print("  - 200 in 1: ND accepts that protocol version. If the lab check still fails, tell me which version.")
    print("  - 400 in every case, same message: read the message. It says what ND wants.")
    print("  - 401/403 in 1 but not 4: wrong API key or user. 404: wrong ND_URL or ND version without MCP.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
