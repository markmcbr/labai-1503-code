"""
test_llm_auth.py — offline check of the token handling. No real accounts needed:
a small fake server plays both the token endpoint and the chat endpoint.

    python tests/test_llm_auth.py

Covers: the Basic header, token parsing, reuse, refresh before expiry, the
retry after a 401, error causes, and that secrets never show up in errors.
"""
from __future__ import annotations

import base64
import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))

CLIENT_ID, CLIENT_SECRET, APP_KEY = "client-abc", "s3cret-value-123", "appkey-value-456"
GOOD_BASIC = base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()


class Fake(BaseHTTPRequestHandler):
    """/token issues token-1, token-2, ...; /chat accepts only the newest token."""
    issued = 0
    expires_in = 3600
    reject_chat_once = False
    busy_chat_left = 0           # how many chat calls get a 429 first
    busy_header = None           # Retry-After header to send with the 429, if any
    seen_chat_bodies: list = []
    seen_chat_auth: list = []
    seen_chat_headers: list = []

    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(n).decode()
        if self.path == "/token":
            if self.headers.get("Authorization") != f"Basic {GOOD_BASIC}" or "grant_type=client_credentials" not in raw:
                # Echoes what it was sent, on purpose, to prove redact() hides it
                sent = (self.headers.get("Authorization") or "").replace("Basic ", "")
                try:
                    sent = base64.b64decode(sent).decode()
                except Exception:
                    pass
                return self._send(401, {"error": "invalid_client", "detail": f"bad creds {sent}"})
            Fake.issued += 1
            return self._send(200, {"token_type": "Bearer", "expires_in": Fake.expires_in,
                                    "access_token": f"token-{Fake.issued}-xyz", "scope": "customscope"})
        if self.path == "/chat/completions":
            # The chat-ai gateway reads the token from "api-key"; Authorization: Bearer also works here
            presented = self.headers.get("api-key") or self.headers.get("Authorization")
            Fake.seen_chat_auth.append(presented)
            Fake.seen_chat_headers.append({"api-key": self.headers.get("api-key"),
                                           "authorization": self.headers.get("Authorization")})
            Fake.seen_chat_bodies.append(json.loads(raw))
            if Fake.busy_chat_left > 0:
                Fake.busy_chat_left -= 1
                data = json.dumps({"error": {"message": "Requests have exceeded the throughput limit on your "
                                                        "deployment: Please retry after 20637.12 milliseconds.",
                                             "code": "RateLimitReached"}}).encode()
                self.send_response(429)
                self.send_header("Content-Type", "application/json")
                if Fake.busy_header:
                    self.send_header("Retry-After", Fake.busy_header)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                return self.wfile.write(data)
            if Fake.reject_chat_once:
                Fake.reject_chat_once = False
                return self._send(401, {"error": "token expired"})
            if (presented or "").replace("Bearer ", "") != f"token-{Fake.issued}-xyz":
                return self._send(401, {"error": "stale token"})
            return self._send(200, {"choices": [{"message": {"role": "assistant", "content": "READY"}}]})
        self._send(404, {})


class AuthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), Fake)
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        Fake.issued, Fake.expires_in, Fake.reject_chat_once = 0, 3600, False
        Fake.busy_chat_left, Fake.busy_header = 0, None
        Fake.seen_chat_bodies, Fake.seen_chat_auth, Fake.seen_chat_headers = [], [], []
        for k in [k for k in os.environ if k.startswith("LLM_")]:
            del os.environ[k]
        os.environ.update({
            "LLM_URL": f"{self.base}/chat/completions", "LLM_FORMAT": "openai", "LLM_SEND_MODEL": "false",
            "LLM_TOKEN_URL": f"{self.base}/token", "LLM_CLIENT_ID": CLIENT_ID,
            "LLM_CLIENT_SECRET": CLIENT_SECRET, "LLM_APP_KEY": APP_KEY,
            "LLM_APP_KEY_FIELD": "user", "LLM_APP_KEY_JSON_KEY": "appkey"})

    def provider(self, **kw):
        from llm_auth import TokenProvider
        return TokenProvider(url=f"{self.base}/token", client_id=CLIENT_ID,
                             client_secret=CLIENT_SECRET, **kw)

    def test_fetch_and_reuse(self):
        p = self.provider()
        t = p.get()
        self.assertEqual(t, "token-1-xyz")
        self.assertEqual(p.get(), t)                 # reused, not fetched again
        self.assertEqual(p.fetches, 1)
        self.assertEqual((p.expires_in, p.token_type, p.token_scope), (3600, "Bearer", "customscope"))
        self.assertNotIn(t, p.describe())            # describe() never shows the token

    def test_refresh_when_close_to_expiry(self):
        Fake.expires_in = 100
        p = self.provider(margin=300)                # margin larger than the lifetime
        p.get()
        p.get()
        self.assertEqual(p.fetches, 2)               # every call refreshes

    def test_force_refresh(self):
        p = self.provider()
        p.get()
        self.assertEqual(p.get(force=True), "token-2-xyz")

    def test_bad_credentials(self):
        from llm_auth import TokenError, TokenProvider
        p = TokenProvider(url=f"{self.base}/token", client_id=CLIENT_ID, client_secret="wrong-secret-999")
        with self.assertRaises(TokenError) as cm:
            p.get()
        self.assertEqual(cm.exception.kind, "credentials")
        self.assertIn("HTTP 401", str(cm.exception))
        self.assertNotIn("wrong-secret-999", str(cm.exception))   # the fake server echoed it; redact() hid it

    def test_unreachable(self):
        from llm_auth import TokenError, TokenProvider
        p = TokenProvider(url="http://127.0.0.1:9/token", client_id=CLIENT_ID,
                          client_secret=CLIENT_SECRET, timeout=3)
        with self.assertRaises(TokenError) as cm:
            p.get()
        self.assertEqual(cm.exception.kind, "network")

    def test_no_credentials(self):
        from llm_auth import TokenError, TokenProvider
        with self.assertRaises(TokenError) as cm:
            TokenProvider(url=f"{self.base}/token").get()
        self.assertEqual(cm.exception.kind, "config")

    def test_basic_auth_value_works_too(self):
        from llm_auth import TokenProvider
        self.assertEqual(TokenProvider(url=f"{self.base}/token", basic_auth=GOOD_BASIC).get(), "token-1-xyz")

    def test_chat_sends_token_in_api_key_header_and_app_key(self):
        from llm import LLM
        reply = LLM().chat([{"role": "user", "content": "hi"}], [])
        self.assertEqual(reply["content"], "READY")
        # the chat-ai gateway wants the raw token in "api-key", not "Authorization: Bearer"
        self.assertEqual(Fake.seen_chat_headers, [{"api-key": "token-1-xyz", "authorization": None}])
        self.assertEqual(json.loads(Fake.seen_chat_bodies[0]["user"]), {"appkey": APP_KEY})

    def test_app_key_is_trimmed_and_placeholder_is_not_sent(self):
        from llm import LLM
        os.environ["LLM_APP_KEY"] = f"  {APP_KEY}\r\n"          # a paste with stray whitespace
        LLM().chat([{"role": "user", "content": "hi"}], [])
        self.assertEqual(json.loads(Fake.seen_chat_bodies[-1]["user"]), {"appkey": APP_KEY})

        os.environ["LLM_APP_KEY"] = "CHANGE-ME"
        llm = LLM()
        llm.chat([{"role": "user", "content": "hi"}], [])
        self.assertNotIn("user", Fake.seen_chat_bodies[-1])     # a placeholder is not an app key
        self.assertIn("CHANGE-ME", llm.app_key_summary())

    def test_app_key_summary_never_shows_the_key(self):
        from llm import LLM
        s = LLM().app_key_summary()
        self.assertNotIn(APP_KEY, s)
        self.assertIn(f"({len(APP_KEY)} characters)", s)
        self.assertIn("'user' field", s)
        os.environ["LLM_APP_KEY_FIELD"] = ""
        self.assertIn("not being sent", LLM().app_key_summary())

    def test_built_in_defaults_when_env_is_minimal(self):
        # A slim .env has only the base URL, deployment and credentials
        from llm import LLM
        for k in ("LLM_URL", "LLM_FORMAT", "LLM_SEND_MODEL", "LLM_APP_KEY_FIELD", "LLM_APP_KEY_JSON_KEY"):
            os.environ.pop(k, None)
        os.environ.update({"LLM_BASE_URL": "https://gw.example/", "LLM_DEPLOYMENT": "some-model"})
        llm = LLM()
        self.assertEqual(llm.url, "https://gw.example/openai/deployments/some-model/chat/completions")
        self.assertEqual(llm.model, "some-model")
        self.assertEqual((llm.key_field, llm.key_json_key, llm.send_model), ("user", "appkey", False))
        os.environ["LLM_URL"] = "https://other.example/v1"        # an explicit URL still wins
        self.assertEqual(LLM().url, "https://other.example/v1")
        self.assertTrue(LLM().send_model)                          # no /deployments/ in it

    def test_token_header_can_be_authorization_bearer(self):
        from llm import LLM
        os.environ["LLM_TOKEN_HEADER"] = "Authorization"
        LLM().chat([{"role": "user", "content": "hi"}], [])
        self.assertEqual(Fake.seen_chat_headers, [{"api-key": None, "authorization": "Bearer token-1-xyz"}])

    def test_chat_retries_once_after_401(self):
        from llm import LLM
        llm = LLM()
        llm.chat([{"role": "user", "content": "hi"}], [])
        Fake.reject_chat_once = True                 # gateway says 401 once
        self.assertEqual(llm.chat([{"role": "user", "content": "hi"}], [])["content"], "READY")
        self.assertEqual(llm.tokens.fetches, 2)      # a new token was fetched for the retry

    def test_chat_waits_out_a_429_as_the_gateway_asks_and_retries(self):
        from llm import LLM
        llm = LLM()
        Fake.busy_chat_left = 2                      # two 429s, then a good reply
        with mock.patch("llm.time.sleep") as sleep:
            self.assertEqual(llm.chat([{"role": "user", "content": "hi"}], [])["content"], "READY")
        self.assertEqual([round(c.args[0], 1) for c in sleep.call_args_list], [20.6, 20.6])

    def test_retry_after_header_wins_over_the_body(self):
        from llm import LLM
        llm = LLM()
        Fake.busy_chat_left, Fake.busy_header = 1, "4"
        with mock.patch("llm.time.sleep") as sleep:
            llm.chat([{"role": "user", "content": "hi"}], [])
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [4.0])

    def test_gives_up_after_retries_with_a_plain_message(self):
        from llm import LLM
        llm = LLM()
        Fake.busy_chat_left = 99
        with mock.patch("llm.time.sleep") as sleep:
            with self.assertRaises(RuntimeError) as cm:
                llm.chat([{"role": "user", "content": "hi"}], [])
        msg = str(cm.exception)
        self.assertIn("busy", msg)
        self.assertIn("about 21 seconds", msg)
        self.assertEqual(sleep.call_count, 3)        # LLM_RETRIES default: 3 waits, 4 tries in all
        for secret in (CLIENT_SECRET, APP_KEY, GOOD_BASIC):
            self.assertNotIn(secret, msg)

    def test_other_errors_are_not_retried(self):
        from llm import LLM
        llm = LLM()
        llm.url = f"{self.base}/nope"                # 404
        with mock.patch("llm.time.sleep") as sleep:
            with self.assertRaisesRegex(RuntimeError, "LLM HTTP 404"):
                llm.chat([{"role": "user", "content": "hi"}], [])
        sleep.assert_not_called()

    def test_chat_error_hides_secrets(self):
        from llm import LLM
        llm = LLM()
        llm.chat([{"role": "user", "content": "hi"}], [])
        llm.tokens._token = "stale"                  # force a stale token with no 401 recovery possible
        Fake.issued = 99                             # server now expects token-99
        os.environ["LLM_URL"] = f"{self.base}/nope"  # 404
        llm.url = os.environ["LLM_URL"]
        with self.assertRaises(RuntimeError) as cm:
            llm.chat([{"role": "user", "content": "hi"}], [])
        msg = str(cm.exception)
        for secret in (CLIENT_SECRET, APP_KEY, GOOD_BASIC):
            self.assertNotIn(secret, msg)

    def test_redact(self):
        from llm_auth import redact, register_secret
        register_secret("my-long-secret")
        self.assertEqual(redact("a my-long-secret b"), "a *** b")
        self.assertTrue(len(redact("x" * 1000, limit=50)) <= 52)

    def test_audit_log_scrubs_known_secrets(self):
        import tempfile
        import core as main                          # the agent loop (and its audit log) lives in agent/core.py
        from llm_auth import register_env_secrets
        register_env_secrets()                       # picks up LLM_CLIENT_SECRET and LLM_APP_KEY from the environment
        main.AUDIT_LOG = Path(tempfile.mkdtemp()) / "audit.jsonl"
        main.audit({"server": "aci", "tool": "t", "args": {"note": f"x {CLIENT_SECRET} y {APP_KEY}"},
                    "status": "ok"})
        line = main.AUDIT_LOG.read_text()
        self.assertNotIn(CLIENT_SECRET, line)
        self.assertNotIn(APP_KEY, line)
        self.assertIn("***", line)
        self.assertEqual(json.loads(line)["tool"], "t")   # still valid JSON

    def test_mcp_servers_do_not_inherit_model_credentials(self):
        import core as main
        os.environ["APIC_URL"] = "https://apic.example"
        env = main.child_env()
        self.assertEqual(env["APIC_URL"], "https://apic.example")   # lab settings still pass through
        self.assertFalse([k for k in env if k.startswith("LLM_")])  # model credentials do not
        del os.environ["APIC_URL"]

    def test_static_key_still_works_without_client_credentials(self):
        from llm import LLM
        for k in ("LLM_CLIENT_ID", "LLM_CLIENT_SECRET"):
            del os.environ[k]
        os.environ["LLM_API_KEY"] = "static-key-123"
        llm = LLM()
        self.assertIsNone(llm.tokens)
        self.assertEqual(llm._headers()["Authorization"], "Bearer static-key-123")


if __name__ == "__main__":
    unittest.main(verbosity=2)
