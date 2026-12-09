"""
check_lab.py — confirm every lab system is reachable before starting.
Run from the repo root:  python scripts/check_lab.py
Just some systems:       python scripts/check_lab.py --only env intersight aci nd llm
Each check prints PASS or FAIL with the reason.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import requests
import urllib3
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
urllib3.disable_warnings()
results = []

# python scripts/check_lab.py --only aci nd   -> run just those checks
ONLY = {a.lower() for a in sys.argv[sys.argv.index("--only") + 1:]} if "--only" in sys.argv else set()
KEYS = {".env": "env", "Intersight": "intersight", "ACI (APIC)": "aci",
        "Nexus Dash.": "nd", "AI model": "llm"}


def check(name):
    def wrap(fn):
        if ONLY and KEYS[name] not in ONLY:
            return fn
        try:
            detail = fn()
            results.append(True)
            print(f"  PASS  {name:<12} {detail or ''}")
        except Exception as e:
            while isinstance(e, BaseExceptionGroup) and e.exceptions:  # async errors come wrapped
                e = e.exceptions[0]
            results.append(False)
            print(f"  FAIL  {name:<12} {type(e).__name__}: {str(e)[:200]}")
        return fn
    return wrap


print("Checking lab systems...\n")


@check(".env")
def _():
    if not (ROOT / ".env").exists():
        raise RuntimeError("no .env — run scripts/setup.ps1")
    from dotenv import dotenv_values
    # LLM_URL is built from other settings; LLM_API_KEY* are leftovers from before tokens.
    # LLM_BASIC_AUTH is optional, and when it is set the client id and secret aren't needed.
    values = dotenv_values(ROOT / ".env")
    ignore = {"LLM_URL", "LLM_API_KEY", "LLM_API_KEY_HEADER", "LLM_BASIC_AUTH"}
    basic = (values.get("LLM_BASIC_AUTH") or "").strip()
    if basic and "CHANGE-ME" not in basic:
        ignore |= {"LLM_CLIENT_ID", "LLM_CLIENT_SECRET"}
    missing = [k for k, v in values.items() if v and "CHANGE-ME" in v and k not in ignore]
    if missing:
        raise RuntimeError("still CHANGE-ME: " + ", ".join(sorted(missing)))
    return "all values set"


@check("Intersight")
def _():
    from intersight_auth import IntersightAuth
    key = Path(os.getenv("INTERSIGHT_SECRET_KEY_FILE", "").strip())
    key = key if key.is_absolute() else ROOT / key      # relative = inside the repo folder
    auth = IntersightAuth(api_key_id=os.getenv("INTERSIGHT_KEY_ID"), secret_key_filename=str(key))
    base = os.getenv("INTERSIGHT_BASE_URL", "https://intersight.com").rstrip("/")
    r = requests.get(f"{base}/api/v1/compute/PhysicalSummaries?$count=true", auth=auth, timeout=30)
    r.raise_for_status()
    return f"{r.json().get('Count', '?')} servers visible"


@check("ACI (APIC)")
def _():
    s = requests.Session()
    s.verify = os.getenv("APIC_VERIFY_TLS", "false").lower() == "true"
    url = os.getenv("APIC_URL", "").rstrip("/")
    s.post(f"{url}/api/aaaLogin.json", timeout=30, json={"aaaUser": {"attributes": {
        "name": os.getenv("APIC_USER"), "pwd": os.getenv("APIC_PASSWORD")}}}).raise_for_status()
    r = s.get(f"{url}/api/class/fabricNode.json", timeout=30)
    r.raise_for_status()
    roles = [n["fabricNode"]["attributes"].get("role") for n in r.json()["imdata"]]
    switches = [x for x in roles if x in ("leaf", "spine")]
    if not switches:
        raise RuntimeError("APIC answers, but no leaves or spines are registered. "
                           "Run: python scripts\\bootstrap_aci_fabric.py")
    return (f"{len(roles)} fabric nodes ({roles.count('spine')} spines, "
            f"{roles.count('leaf')} leaves, {roles.count('controller')} APIC)")


@check("Nexus Dash.")
def _():
    import asyncio
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    verify = os.getenv("ND_VERIFY_TLS", "false").lower() == "true"
    url = os.getenv("ND_URL", "").rstrip("/") + "/api/v1/mcp"
    headers = {"X-Nd-Apikey": os.getenv("ND_API_KEY", ""), "X-Nd-Username": os.getenv("ND_USER", "")}

    def factory(headers=None, timeout=None, auth=None):
        return httpx.AsyncClient(headers=headers, timeout=timeout, auth=auth, verify=verify)

    async def probe():
        async with streamablehttp_client(url, headers=headers, httpx_client_factory=factory) as (r, w, _):
            async with ClientSession(r, w) as session:
                await session.initialize()
                return len((await session.list_tools()).tools)

    try:
        return f"built-in MCP server answered with {asyncio.run(probe())} tools"
    except BaseException as e:
        while isinstance(e, BaseExceptionGroup) and e.exceptions:
            e = e.exceptions[0]
        if isinstance(e, httpx.HTTPStatusError):
            raise RuntimeError(f"ND answered HTTP {e.response.status_code} at /api/v1/mcp. "
                               "Run: python scripts\\probe_nd.py") from None
        raise


@check("AI model")
def _():
    sys.path.insert(0, str(ROOT / "agent"))
    from llm import LLM
    llm = LLM()
    reply = llm.chat([{"role": "user", "content": "Reply with the single word READY."}], [])
    # The token step is part of this line, so the attendee check stays at five PASS lines
    return f"model replied: {reply['content'].strip()[:40]} ({llm.auth_summary()})"


ok = all(results)
if ONLY:
    # A partial run cannot say the lab is ready; only the full check can
    print(f"\n{'Those checks passed.' if ok else 'Fix the FAIL lines, then re-run.'}")
else:
    print(f"\n{'All checks passed — you are ready for Lab 01.' if ok else 'Fix the FAIL lines, then re-run.'}")
sys.exit(0 if ok else 1)
