"""
llm.py — one small adapter between the agent and the model endpoint.

The agent keeps its conversation in OpenAI-style messages. This module
translates to whatever the endpoint speaks, set by LLM_FORMAT in .env:

    openai  -> POST {LLM_URL}/chat/completions        (OpenAI-compatible gateway,
               including Azure-style /openai/deployments/<name>/chat/completions)
    gemini  -> POST {LLM_URL}/v1beta/models/{model}:generateContent  (native Gemini)

If the endpoint turns out to need something different, this is the only
file that should change.
"""
from __future__ import annotations

import json
import os
import re
import time
import uuid

import requests

from llm_auth import TokenProvider, redact, register_secret

# Replies that mean "slow down, try again shortly"
BUSY_CODES = (429, 503)

# JSON Schema keys the native Gemini API rejects in function declarations
_GEMINI_DROP_KEYS = {"$schema", "additionalProperties", "title", "default", "examples"}


def _sanitize_schema(schema):
    """Strip schema keys that native Gemini function declarations don't accept."""
    if isinstance(schema, dict):
        return {k: _sanitize_schema(v) for k, v in schema.items() if k not in _GEMINI_DROP_KEYS}
    if isinstance(schema, list):
        return [_sanitize_schema(s) for s in schema]
    return schema


class LLM:
    def __init__(self):
        # The address is built from LLM_BASE_URL and LLM_DEPLOYMENT. LLM_URL
        # overrides it for a gateway with a different layout.
        deployment = os.getenv("LLM_DEPLOYMENT", "").strip() or "gemini-3.1-flash-lite"
        url = os.getenv("LLM_URL", "").strip()
        if not url:
            base = os.getenv("LLM_BASE_URL", "").strip().rstrip("/")
            if not base:
                raise KeyError("LLM_BASE_URL")
            url = f"{base}/openai/deployments/{deployment}/chat/completions"
        self.url = url.rstrip("/")
        self.fmt = os.getenv("LLM_FORMAT", "openai").lower()
        self.model = os.getenv("LLM_MODEL", "").strip() or deployment
        # Main credential. When .env has client credentials (LLM_CLIENT_ID and
        # LLM_CLIENT_SECRET) we trade them for a short-lived token (llm_auth.py)
        # and send it in the LLM_TOKEN_HEADER header. The chat-ai gateway reads
        # it from "api-key: <token>" (the default); set LLM_TOKEN_HEADER=Authorization
        # for gateways that want "Authorization: Bearer <token>".
        # Otherwise a fixed key is used, the way other gateways work.
        # LLM_API_KEY_HEADER picks how:
        #   Authorization (default) -> "Authorization: Bearer <key>"
        #   anything else, e.g. api-key -> "api-key: <key>"
        self.tokens = TokenProvider.from_env() if TokenProvider.env_configured() else None
        self.token_header = os.getenv("LLM_TOKEN_HEADER", "").strip() or "api-key"
        self.api_key = os.getenv("LLM_API_KEY") or os.getenv("LLM_BEARER_TOKEN", "")
        self.api_key_header = os.getenv("LLM_API_KEY_HEADER", "Authorization")
        register_secret(self.api_key)
        # Optional app key: as a header, or as a body field. With
        # LLM_APP_KEY_JSON_KEY set, the field holds a JSON string, e.g.
        #   "user": "{\"appkey\": \"<key>\"}"
        raw_app_key = os.getenv("LLM_APP_KEY", "").strip()      # a pasted trailing space would make it invalid
        self.app_key_state = ("not set" if not raw_app_key else
                              "placeholder" if "CHANGE-ME" in raw_app_key else "set")
        self.app_key = raw_app_key if self.app_key_state == "set" else ""
        register_secret(self.app_key)
        self.key_header = os.getenv("LLM_APP_KEY_HEADER", "")
        # Defaults match the chat-ai gateway: "user": "{\"appkey\": \"<key>\"}"
        self.key_field = os.getenv("LLM_APP_KEY_FIELD", "user")
        self.key_json_key = os.getenv("LLM_APP_KEY_JSON_KEY", "appkey")
        # Azure-style deployment URLs carry the model in the path, so the
        # body shouldn't send "model" as well (default: off for those URLs)
        self.send_model = os.getenv("LLM_SEND_MODEL", "false" if "/deployments/" in self.url else "true").lower() == "true"
        self.api_version = os.getenv("LLM_API_VERSION", "")
        self.stop = [x for x in os.getenv("LLM_STOP", "").split(",") if x]
        self.verify = os.getenv("LLM_VERIFY_TLS", "true").lower() == "true"
        self.timeout = int(os.getenv("LLM_TIMEOUT", "120"))
        self.retries = int(os.getenv("LLM_RETRIES", "3"))     # how many times to wait out a busy reply

    # ---- shared helpers -------------------------------------------------
    def _headers(self, force_token: bool = False) -> dict:
        h = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.tokens:
            # Fetches a token the first time, and again shortly before it expires.
            token = self.tokens.get(force=force_token)
            if self.token_header.lower() == "authorization":
                h["Authorization"] = f"Bearer {token}"
            else:
                h[self.token_header] = token
        elif self.api_key:
            if self.api_key_header.lower() == "authorization":
                h["Authorization"] = f"Bearer {self.api_key}"
            else:
                h[self.api_key_header] = self.api_key
        if self.app_key and self.key_header:
            h[self.key_header] = self.app_key
        return h

    def app_key_summary(self) -> str:
        """A safe line about the app key (never the key itself), for troubleshooting."""
        if self.app_key_state == "not set":
            return "LLM_APP_KEY is empty in .env."
        if self.app_key_state == "placeholder":
            return "LLM_APP_KEY is still CHANGE-ME in .env. Run  .\\lab.cmd setup --all  and enter it."
        if not self.key_field:
            return "LLM_APP_KEY is set, but LLM_APP_KEY_FIELD is empty, so it is not being sent. Set it to user."
        odd = " It contains quotes or spaces, which it should not." if any(c in self.app_key for c in " \"'") else ""
        shape = (f'as JSON {{"{self.key_json_key}": ...}}' if self.key_json_key else "as plain text")
        return (f"LLM_APP_KEY is set ({len(self.app_key)} characters) and is sent in the "
                f"'{self.key_field}' field {shape}.{odd}")

    def auth_summary(self) -> str:
        """A safe line about how the model is authenticated (never a secret)."""
        if self.tokens:
            return f"token ok, {self.tokens.expires_in}s" if self.tokens.fetches else "token not fetched yet"
        return "static key" if self.api_key else "no key"

    def _send(self, endpoint: str, body: dict, params) -> requests.Response:
        for attempt in (1, 2):
            try:
                r = requests.post(endpoint, headers=self._headers(force_token=attempt == 2), json=body,
                                  params=params, verify=self.verify, timeout=self.timeout)
            except requests.exceptions.RequestException as e:
                raise RuntimeError(f"LLM request failed: {type(e).__name__}: {redact(e, 300)}") from None
            # A 401 with a token usually means it just expired (or was revoked):
            # get a new one and try once more before giving up.
            if r.status_code == 401 and self.tokens and attempt == 1:
                continue
            return r

    def _busy_wait(self, r: requests.Response, n: int) -> float:
        """Seconds to wait before retrying a busy reply: the gateway's own Retry-After (header,
        or the 'Please retry after N milliseconds' text it puts in the body), else a short
        growing pause. Kept between 1 and 30 seconds."""
        header = (r.headers.get("Retry-After") or "").strip()
        said = re.search(r"retry after\s*(\d+(?:\.\d+)?)\s*(milliseconds|ms|seconds|s)\b", r.text or "", re.I)
        if re.fullmatch(r"\d+(\.\d+)?", header):
            secs = float(header)
        elif said:
            secs = float(said.group(1))
            if said.group(2).lower() in ("ms", "milliseconds"):
                secs /= 1000
        else:
            secs = 2 ** (n + 1)
        return min(max(secs, 1.0), 30.0)

    def _post(self, endpoint: str, body: dict) -> dict:
        if self.app_key and self.key_field:
            body[self.key_field] = (json.dumps({self.key_json_key: self.app_key})
                                    if self.key_json_key else self.app_key)
        params = {"api-version": self.api_version} if self.api_version else None
        # 429 (throughput limit) and 503 are the gateway asking us to slow down. The lab's
        # deployment is shared by the whole room, so wait as it asks and try again.
        for retry in range(self.retries + 1):
            r = self._send(endpoint, body, params)
            if r.status_code not in BUSY_CODES or retry == self.retries:
                break
            time.sleep(self._busy_wait(r, retry))
        if r.status_code in BUSY_CODES:
            wait = self._busy_wait(r, self.retries)
            raise RuntimeError(f"The model is busy: the gateway's throughput limit for this deployment "
                               f"was hit (HTTP {r.status_code}), and it is shared by the room. "
                               f"Wait about {wait:.0f} seconds and ask again.")
        if r.status_code >= 400:
            raise RuntimeError(f"LLM HTTP {r.status_code}: {redact(r.text, 800)}")
        return r.json()

    def chat(self, messages: list[dict], tools: list[dict]) -> dict:
        """
        messages: OpenAI-style. tools: [{"name","description","parameters"}].
        Returns {"content": str, "tool_calls": [{"id","name","args"}], "raw_message": dict}
        raw_message is appended to history as-is so provider-specific fields survive.
        """
        return self._chat_openai(messages, tools) if self.fmt == "openai" \
            else self._chat_gemini(messages, tools)

    # ---- OpenAI-compatible ----------------------------------------------
    def _chat_openai(self, messages, tools):
        endpoint = self.url if self.url.endswith("/chat/completions") else f"{self.url}/chat/completions"
        clean = [{k: v for k, v in m.items() if not k.startswith("_")} for m in messages]
        body = {"messages": clean}
        if self.send_model:
            body["model"] = self.model
        if self.stop:
            body["stop"] = self.stop
        if tools:
            body["tools"] = [{"type": "function", "function": t} for t in tools]
        msg = self._post(endpoint, body)["choices"][0]["message"]
        calls = []
        for c in msg.get("tool_calls") or []:
            args = c["function"].get("arguments") or "{}"
            calls.append({"id": c["id"], "name": c["function"]["name"],
                          "args": json.loads(args) if isinstance(args, str) else args})
        raw = {"role": "assistant", "content": msg.get("content")}
        if msg.get("tool_calls"):
            raw["tool_calls"] = msg["tool_calls"]
        return {"content": msg.get("content") or "", "tool_calls": calls, "raw_message": raw}

    # ---- Native Gemini --------------------------------------------------
    def _chat_gemini(self, messages, tools):
        endpoint = self.url if ":generateContent" in self.url \
            else f"{self.url}/v1beta/models/{self.model}:generateContent"
        system, contents = None, []
        for m in messages:
            if m["role"] == "system":
                system = {"parts": [{"text": m["content"]}]}
            elif m["role"] == "user":
                contents.append({"role": "user", "parts": [{"text": m["content"]}]})
            elif m["role"] == "assistant":
                # Replay the model's original parts: Gemini 3 models expect their
                # thought signatures back on function-call turns.
                parts = m.get("_gemini_parts") or [{"text": m.get("content") or ""}]
                contents.append({"role": "model", "parts": parts})
            elif m["role"] == "tool":
                part = {"functionResponse": {"name": m["name"],
                                             "response": {"result": m["content"]}}}
                # Consecutive tool results go in one user turn
                if contents and contents[-1]["role"] == "user" and \
                        "functionResponse" in contents[-1]["parts"][0]:
                    contents[-1]["parts"].append(part)
                else:
                    contents.append({"role": "user", "parts": [part]})
        body = {"contents": contents}
        if system:
            body["systemInstruction"] = system
        if tools:
            body["tools"] = [{"functionDeclarations": [
                {"name": t["name"], "description": t["description"],
                 "parameters": _sanitize_schema(t["parameters"])} for t in tools]}]
        cand = self._post(endpoint, body)["candidates"][0]
        parts = cand.get("content", {}).get("parts", [])
        text = "".join(p.get("text", "") for p in parts if "text" in p and not p.get("thought"))
        calls = [{"id": f"call_{uuid.uuid4().hex[:8]}", "name": p["functionCall"]["name"],
                  "args": p["functionCall"].get("args", {})}
                 for p in parts if "functionCall" in p]
        raw = {"role": "assistant", "content": text, "_gemini_parts": parts}
        if calls:
            raw["tool_calls"] = [{"id": c["id"], "type": "function",
                                  "function": {"name": c["name"], "arguments": json.dumps(c["args"])}}
                                 for c in calls]
        return {"content": text, "tool_calls": calls, "raw_message": raw}
