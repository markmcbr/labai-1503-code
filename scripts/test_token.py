"""
test_token.py — get the AI gateway token and say whether it worked.

    python scripts/test_token.py              # fetch a token
    python scripts/test_token.py --refresh    # also prove a token refresh works

Prints PASS with how long the token is valid, or FAIL with the likely cause.
It never prints the token or the credentials.

--refresh makes the agent's token provider treat the token as "about to
expire", so the next model call has to fetch a new one. Two model calls must
still succeed. That's what happens in a long lab session.
"""
from __future__ import annotations

import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
sys.path.insert(0, str(ROOT / "agent"))
from llm_auth import DEFAULT_TOKEN_URL, TokenError, TokenProvider, redact  # noqa: E402

HINTS = {
    "config": "Run  .\\lab.cmd setup  and fill in LLM_BASIC_AUTH (or LLM_CLIENT_ID and LLM_CLIENT_SECRET).",
    "credentials": ("The token endpoint refused the client id/secret. Compare them with your curl test: "
                    "the Basic value is base64 of client_id:client_secret."),
    "network": ("Can't reach the token endpoint. Check the network, VPN and proxy (HTTPS_PROXY), "
                "and LLM_TOKEN_URL in .env."),
    "response": "The endpoint answered, but not with a token. Check LLM_TOKEN_URL and LLM_TOKEN_SCOPE.",
}


def fail(e: TokenError) -> None:
    print(f"  FAIL  {redact(e)}")
    print(f"        {HINTS.get(e.kind, '')}")
    sys.exit(1)


def main() -> None:
    if not TokenProvider.env_configured():
        fail(TokenError("config", "no client credentials in .env"))
    p = TokenProvider.from_env()
    print(f"Token endpoint: {p.url or DEFAULT_TOKEN_URL}\n")

    print("Get a token")
    try:
        p.get()
    except TokenError as e:
        fail(e)
    print(f"  PASS  {p.describe()}")
    if p.expires_in < 600:
        print(f"  WARN  token lives only {p.expires_in}s; the refresh margin is {p.margin}s")

    if "--refresh" in sys.argv:
        print("\nRefresh the token")
        p.margin = p.expires_in + 60          # now every call counts as 'about to expire'
        try:
            p.get()
        except TokenError as e:
            fail(e)
        if p.fetches < 2:
            print("  FAIL  asked for a refresh but no new token was fetched")
            sys.exit(1)
        print(f"  PASS  a new token was fetched ({p.fetches} fetches so far)")

        print("\nTwo model calls, each needing a fresh token")
        llm = None
        try:
            from llm import LLM
            llm = LLM()
            if llm.tokens is None:
                print("  SKIP  the model isn't set up to use tokens")
            else:
                llm.tokens.margin = 10 ** 6   # every model call fetches a new token first
                for n in (1, 2):
                    reply = llm.chat([{"role": "user", "content": "Reply with the single word READY."}], [])
                    print(f"  PASS  call {n}: model replied {reply['content'].strip()[:20]!r} "
                          f"(fetches: {llm.tokens.fetches})")
        except Exception as e:
            print(f"  FAIL  {redact(e)}")
            if llm is not None and "appkey" in str(e).lower():
                print(f"        {llm.app_key_summary()}")
            sys.exit(1)

    print("\nThe token step works.")


if __name__ == "__main__":
    main()
