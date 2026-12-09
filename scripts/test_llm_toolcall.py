"""
test_llm_toolcall.py — check the AI model endpoint in three steps, using the
same model adapter as the agent (agent/llm.py), so a PASS here means the
agent will reach the model the same way.

    python scripts/test_llm_toolcall.py
    python scripts/test_llm_toolcall.py --chat "Say hello" --tool "Is fabric X healthy? Use your tools."

Test 0  token        — trade the client credentials for a token (skipped when
                       .env uses a fixed key instead)
Test 1  plain chat   — ask a question, get an answer
Test 2  tool calling — offer the model one tool; it must ask to call it.
                       The agent needs this to use MCP at all.

A failure says which layer broke: the token, the chat call, or tool calling.
Nothing here prints the token, the credentials or the app key.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
sys.path.insert(0, str(ROOT / "agent"))
from llm import LLM  # noqa: E402
from llm_auth import TokenError, redact  # noqa: E402

TOOL = {
    "name": "get_fabric_health",
    "description": "Return the health score of a data center fabric.",
    "parameters": {
        "type": "object",
        "properties": {"fabric": {"type": "string", "description": "Fabric name"}},
        "required": ["fabric"],
    },
}

TOKEN_HINTS = {
    "config": "Run  .\\lab.cmd setup  and fill in LLM_BASIC_AUTH (or LLM_CLIENT_ID and LLM_CLIENT_SECRET).",
    "credentials": "The token endpoint refused the client id/secret. Compare them with your curl test.",
    "network": "Can't reach the token endpoint. Check the network, VPN and proxy.",
    "response": "The token endpoint answered without a token. Check LLM_TOKEN_URL.",
}


def chat_hint(message: str) -> str:
    if "HTTP 401" in message or "HTTP 403" in message:
        return ("The token was accepted by the token endpoint, but the gateway refused the call. "
                "Check LLM_APP_KEY, and LLM_TOKEN_SCOPE if the gateway needs a scope.")
    if "appkey" in message.lower():
        return ("The gateway wants a valid app key in the 'user' field. " + LLM().app_key_summary())
    if "HTTP 404" in message:
        return "The chat URL wasn't found. Check LLM_BASE_URL and LLM_DEPLOYMENT."
    if "HTTP 400" in message and "model" in message.lower():
        return "Remove LLM_SEND_MODEL=true from .env; the deployment name in the URL picks the model."
    if "request failed" in message:
        return "Can't reach the gateway. Check the network, VPN and proxy."
    return "The endpoint, token or app key isn't right yet. Compare .env with your curl test."


DEFAULT_CHAT = "Explain how quantum computing works in 100 words"
DEFAULT_TOOL = "What is the health of the fabric named LAB-FABRIC? Use your tools."


def main():
    import argparse
    p = argparse.ArgumentParser(description="Check the AI model: token, plain chat, tool calling.")
    p.add_argument("--chat", default=DEFAULT_CHAT, help="question for the plain chat test")
    p.add_argument("--tool", default=DEFAULT_TOOL, help="question for the tool calling test (the model should call get_fabric_health)")
    args = p.parse_args()
    llm = LLM()
    print(f"Endpoint: {llm.url}\nFormat:   {llm.fmt}\nAuth:     "
          f"{'client credentials -> token' if llm.tokens else 'fixed key'}\n")

    print("Test 0 — token")
    if llm.tokens is None:
        print("  SKIP  .env has no LLM_BASIC_AUTH or LLM_CLIENT_ID / LLM_CLIENT_SECRET; using a fixed key\n")
    else:
        try:
            llm.tokens.get()
        except TokenError as e:
            print(f"  FAIL  {redact(e)}")
            print(f"        {TOKEN_HINTS.get(e.kind, '')}")
            sys.exit(3)
        print(f"  PASS  {llm.tokens.describe()}\n")

    print("Test 1 — plain chat")
    try:
        reply = llm.chat([{"role": "user", "content": args.chat}], [])
    except Exception as e:
        print(f"  FAIL  {redact(e)}")
        print(f"        {chat_hint(str(e))}")
        sys.exit(1)
    print(f"  PASS  {redact(reply['content'], 300)}\n")

    print("Test 2 — tool calling")
    try:
        reply = llm.chat([{"role": "user", "content": args.tool}], [TOOL])
    except Exception as e:
        print(f"  FAIL  {redact(e)}")
        print("        Plain chat works but the endpoint rejected the 'tools' field.")
        sys.exit(2)
    if reply["tool_calls"]:
        for c in reply["tool_calls"]:
            print(f"  PASS  model asked to call {c['name']}({json.dumps(c['args'])})")
        print("\nThe model is ready for the agent.")
    else:
        print(f"  FAIL  no tool call. Model said: {redact(reply['content'], 300) or '(empty)'}")
        print("        The endpoint accepted the tool but the model didn't use it.")
        sys.exit(2)


if __name__ == "__main__":
    main()
