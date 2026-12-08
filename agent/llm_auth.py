"""
llm_auth.py — get and refresh the access token for the AI gateway.

The gateway wants a short-lived OAuth2 token, not a fixed key. This module
trades the pod's client credentials for that token:

    POST LLM_TOKEN_URL                      (https://id.cisco.com/oauth2/default/v1/token)
    Authorization: Basic base64(client_id:client_secret)
    grant_type=client_credentials
    -> {"token_type": "Bearer", "expires_in": 3600, "access_token": "..."}

The token lives in memory only. It is fetched the first time it's needed and
fetched again shortly before it expires, so a long session never fails halfway.
Nothing here ever prints or logs the token or the credentials; error text goes
through redact().

Settings (.env):
    LLM_TOKEN_URL           token endpoint
    LLM_CLIENT_ID           client id
    LLM_CLIENT_SECRET       client secret
    LLM_BASIC_AUTH          optional: the ready-made base64 value instead of id + secret
    LLM_TOKEN_SCOPE         optional: sent as "scope" if the endpoint needs it
    LLM_TOKEN_REFRESH_MARGIN  seconds before expiry to refresh (default 300)
    LLM_VERIFY_TLS          true/false, shared with the chat calls
"""
from __future__ import annotations

import base64
import os
import threading
import time

import requests

DEFAULT_TOKEN_URL = "https://id.cisco.com/oauth2/default/v1/token"

# Every secret this process has seen. redact() hides them in any text.
_SECRETS: set[str] = set()


def register_secret(value: str | None) -> None:
    """Remember a secret so redact() can hide it. Short values are ignored."""
    if value and len(value) >= 6 and "CHANGE-ME" not in value:
        _SECRETS.add(value)


def register_env_secrets() -> None:
    """Register the model credentials from the environment (.env), so redact()
    and scrub() hide them from the first line the agent prints."""
    for name in ("LLM_CLIENT_SECRET", "LLM_BASIC_AUTH", "LLM_APP_KEY", "LLM_API_KEY", "LLM_BEARER_TOKEN"):
        register_secret(os.getenv(name, "").strip())


def scrub(text: object) -> str:
    """text with every known secret replaced by ***. Nothing else changes."""
    s = str(text)
    for secret in sorted(_SECRETS, key=len, reverse=True):
        s = s.replace(secret, "***")
    return s


def redact(text: object, limit: int = 400) -> str:
    """scrub(), then one line, cut to `limit` characters. For error messages."""
    s = " ".join(scrub(text).split())
    return s if len(s) <= limit else s[:limit] + " …"


class TokenError(RuntimeError):
    """Getting a token failed. `kind` says why, for the test scripts:
         config       a setting is missing
         credentials  the endpoint rejected the client id/secret (HTTP 400/401/403)
         network      the endpoint couldn't be reached (DNS, proxy, timeout, TLS)
         response     the endpoint answered, but not with a usable token"""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


def _flag(name: str, default: str) -> bool:
    return os.getenv(name, default).strip().lower() == "true"


class TokenProvider:
    def __init__(self, url: str = DEFAULT_TOKEN_URL, client_id: str = "", client_secret: str = "",
                 basic_auth: str = "", scope: str = "", verify: bool = True,
                 timeout: int = 30, margin: int = 300):
        self.url = url
        self.scope = scope
        self.verify = verify
        self.timeout = timeout
        self.margin = margin              # seconds before expiry when we fetch a new token
        if not basic_auth and client_id:
            basic_auth = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
        self._basic = basic_auth
        for s in (client_id, client_secret, basic_auth):
            register_secret(s)
        self._token = ""
        self._expires_at = 0.0
        self.expires_in = 0               # lifetime the endpoint reported for the current token
        self.token_type = ""
        self.token_scope = ""
        self.fetches = 0                  # how many tokens this process has fetched
        self._lock = threading.Lock()

    # ---- construction -----------------------------------------------------
    @staticmethod
    def env_configured() -> bool:
        """True when .env holds client credentials, so the agent should use a token."""
        def real(name: str) -> bool:
            v = os.getenv(name, "").strip()
            return bool(v) and "CHANGE-ME" not in v
        return real("LLM_BASIC_AUTH") or (real("LLM_CLIENT_ID") and real("LLM_CLIENT_SECRET"))

    @classmethod
    def from_env(cls) -> "TokenProvider":
        def real(name: str) -> str:
            v = os.getenv(name, "").strip()
            return "" if "CHANGE-ME" in v else v      # an unfilled placeholder is not a credential
        basic = real("LLM_BASIC_AUTH").strip('"\'').strip()
        if basic.lower().startswith("basic "):        # someone pasted the whole header value
            basic = basic[6:].strip()
        return cls(url=os.getenv("LLM_TOKEN_URL") or DEFAULT_TOKEN_URL,
                   client_id=real("LLM_CLIENT_ID"),
                   client_secret=real("LLM_CLIENT_SECRET"),
                   basic_auth=basic,
                   scope=os.getenv("LLM_TOKEN_SCOPE", "").strip(),
                   verify=_flag("LLM_VERIFY_TLS", "true"),
                   timeout=int(os.getenv("LLM_TIMEOUT", "30")),
                   margin=int(os.getenv("LLM_TOKEN_REFRESH_MARGIN", "300")))

    # ---- use --------------------------------------------------------------
    @property
    def seconds_left(self) -> int:
        return max(0, int(self._expires_at - time.time()))

    def get(self, force: bool = False) -> str:
        """The current token, fetching a new one if there's none, it's about to
        expire, or force=True (after the gateway said 401)."""
        with self._lock:
            if force or not self._token or time.time() >= self._expires_at - self.margin:
                self._fetch()
            return self._token

    def _fetch(self) -> None:
        if not self._basic:
            raise TokenError("config", "no client credentials: set LLM_BASIC_AUTH, or LLM_CLIENT_ID and "
                                       "LLM_CLIENT_SECRET, in .env")
        form = {"grant_type": "client_credentials"}
        if self.scope:
            form["scope"] = self.scope
        try:
            r = requests.post(self.url, data=form, timeout=self.timeout, verify=self.verify,
                              headers={"Accept": "application/json",
                                       "Authorization": f"Basic {self._basic}"})
        except requests.exceptions.RequestException as e:
            raise TokenError("network", f"could not reach {self.url}: {type(e).__name__}: {redact(e, 200)}") from None
        if r.status_code in (400, 401, 403):
            raise TokenError("credentials", f"token endpoint refused the client credentials "
                                            f"(HTTP {r.status_code}): {redact(r.text, 200)}")
        if r.status_code >= 400:
            raise TokenError("response", f"token endpoint returned HTTP {r.status_code}: {redact(r.text, 200)}")
        try:
            data = r.json()
            token = data["access_token"]
            expires_in = int(data.get("expires_in", 3600))
        except (ValueError, KeyError, TypeError):
            raise TokenError("response", "token endpoint answered, but the reply has no access_token") from None
        register_secret(token)
        self._token = token
        self.expires_in = expires_in
        self._expires_at = time.time() + expires_in
        self.token_type = str(data.get("token_type", ""))
        self.token_scope = str(data.get("scope", ""))
        self.fetches += 1

    def describe(self) -> str:
        """One safe line about the current token (never the token itself)."""
        return (f"{self.token_type or 'token'} token, valid {self.expires_in}s"
                + (f", scope {self.token_scope}" if self.token_scope else ""))
