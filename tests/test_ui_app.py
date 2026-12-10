"""
test_ui_app.py - offline checks of the lab web page (ui/app).

    python tests/test_ui_app.py

The page's server runs in-process with a temporary folder behind it, and a fake model and
fake tool session stand in for the real ones. Covers:
  - the access link, the cookie, and that nothing works without it
  - same-site checks on every change and on the chat socket
  - the setup routes: steps, saving the two settings, running a step, fabric numbers
  - the chat: answers, tool cards, the audit log, reload, stop and reset
  - approvals: a write tool never runs until an Approve arrives for that very call,
    a deny or a timeout means it does not run, and an answer sent early or for the
    wrong call does nothing
"""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
for p in (HERE, ROOT / "scripts", ROOT / "agent", ROOT / "ui"):
    sys.path.insert(0, str(p))

import core as agent_core  # noqa: E402
import lab_setup_core as core  # noqa: E402
import test_agent_core as fakes  # noqa: E402
import test_lab_setup as base  # noqa: E402
from app import server as app_server  # noqa: E402
from app.server import create_app  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402
from starlette.websockets import WebSocketDisconnect  # noqa: E402

TOKEN = "test-token-abcdefghijklmnopqrstuvwxyz"
ORIGIN = {"origin": "http://testserver"}
SECRET = "secret-pw-777"


class FakeAgent(agent_core.Agent):
    """The real agent loop with fake tools and a fake model."""

    def __init__(self, approver, replies, session):
        super().__init__(None, approver=approver)
        self.tools = {"get_thing": ("aci", session, fakes.tool("get_thing", True)),
                      "make_thing": ("aci", session, fakes.tool("make_thing", False))}
        self.llm = fakes.FakeLLM([])
        self.llm.replies = replies          # shared list: a test adds replies after the page connects

    async def connect(self):
        return [{"server": "aci", "ok": True, "tools": 2, "error": ""}]


class AppCase(base.SetupCase):
    approval_timeout = 5.0

    def setUp(self):
        super().setUp()
        self.write_env(APIC_URL="https://x", APIC_USER="admin", APIC_PASSWORD="CHANGE-ME", ND_API_KEY="CHANGE-ME")
        self.replies: list = []
        self.tool_session = fakes.FakeSession()
        self.agents: list[FakeAgent] = []
        for target, name, value in [(agent_core, "AUDIT_LOG", self.tmp / "logs" / "audit.jsonl"),
                                    (agent_core, "AUTO_APPROVE", False),
                                    (agent_core, "READ_ONLY_SERVERS", set()),
                                    (agent_core, "LOCAL_ONLY_SERVERS", set())]:
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

        def factory(approver):
            agent = FakeAgent(approver, self.replies, self.tool_session)
            self.agents.append(agent)
            return agent

        self.app = create_app(TOKEN, agent_factory=factory, approval_timeout=self.approval_timeout)
        self.client = TestClient(self.app, base_url="http://testserver")
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.login(self.client)

    def login(self, client):
        r = client.get(f"/?t={TOKEN}", follow_redirects=True)
        self.assertEqual(r.status_code, 200)

    def post(self, path, body=None, headers=ORIGIN):
        return self.client.post(path, json=body or {}, headers=headers)

    # ---- chat helpers ----------------------------------------------------

    def connect(self, client=None):
        return (client or self.client).websocket_connect("/ws/agent", headers=ORIGIN)

    @staticmethod
    def until(ws, kind, limit=60):
        """Read messages until one of this type arrives; returns it and everything before it."""
        seen = []
        for _ in range(limit):
            msg = ws.receive_json()
            seen.append(msg)
            if msg["type"] == kind:
                return msg, seen
        raise AssertionError(f"never saw {kind}; saw {[m['type'] for m in seen]}")

    def ready_socket(self, ws):
        hello, _ = self.until(ws, "hello")
        if not hello["ready"]:
            self.until(ws, "ready")


# ===================================================================
# who may talk to the server
# ===================================================================

class Access(AppCase):
    def test_nothing_works_without_the_access_link(self):
        anon = TestClient(self.app, base_url="http://testserver")
        for path in ("/", "/api/steps", "/api/fabric", "/api/audit"):
            r = anon.get(path)
            self.assertEqual(r.status_code, 401, path)
        for path in ("/api/env", "/api/steps/nd_key/run"):
            r = anon.post(path, json={"key": "ND_API_KEY", "value": "x"}, headers=ORIGIN)
            self.assertEqual(r.status_code, 401, path)

    def test_a_wrong_link_or_cookie_is_refused(self):
        anon = TestClient(self.app, base_url="http://testserver")
        self.assertEqual(anon.get("/?t=wrong").status_code, 401)
        anon.cookies.set("lab_token", "wrong", domain="testserver")
        self.assertEqual(anon.get("/api/steps").status_code, 401)

    def test_the_link_sets_a_locked_down_cookie_and_hides_itself(self):
        anon = TestClient(self.app, base_url="http://testserver")
        r = anon.get(f"/?t={TOKEN}", follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        self.assertEqual(r.headers["location"], "/")
        cookie = r.headers["set-cookie"].lower()
        self.assertIn("httponly", cookie)
        self.assertIn("samesite=strict", cookie)
        page = anon.get("/")
        self.assertEqual(page.status_code, 200)
        self.assertNotIn(TOKEN, page.text)

    def test_changes_need_the_same_site_origin(self):
        body = {"key": "APIC_PASSWORD", "value": SECRET}
        for headers in ({}, {"origin": "http://evil.example"}, {"origin": "http://testserver.evil.example"}):
            r = self.client.post("/api/env", json=body, headers=headers)
            self.assertEqual(r.status_code, 403, headers)
        self.assertNotIn(SECRET, (self.tmp / ".env").read_text())
        self.assertEqual(self.post("/api/env", body).status_code, 200)

    def test_the_chat_socket_needs_the_cookie_and_the_same_site_origin(self):
        anon = TestClient(self.app, base_url="http://testserver")
        for client, headers in [(anon, ORIGIN), (self.client, {}), (self.client, {"origin": "http://evil.example"})]:
            with self.assertRaises(WebSocketDisconnect):
                with client.websocket_connect("/ws/agent", headers=headers):
                    pass

    def test_security_headers(self):
        r = self.client.get("/api/steps")
        self.assertEqual(r.headers["x-content-type-options"], "nosniff")
        self.assertEqual(r.headers["x-frame-options"], "DENY")
        self.assertIn("default-src 'self'", r.headers["content-security-policy"])
        self.assertEqual(r.headers["cache-control"], "no-store")

    def test_the_page_uses_no_inline_script(self):
        html = (Path(app_server.STATIC) / "index.html").read_text()
        self.assertNotIn("<script>", html)
        self.assertNotRegex(html, r"\son\w+=")        # no onclick= style handlers

    def test_unknown_paths_are_404_and_docs_are_off(self):
        self.assertEqual(self.client.get("/nope").status_code, 404)
        self.assertEqual(self.client.get("/docs").status_code, 404)
        self.assertEqual(self.client.get("/openapi.json").status_code, 404)


# ===================================================================
# setup routes
# ===================================================================

class Setup(AppCase):
    def steps(self):
        return self.client.get("/api/steps").json()

    def wait_idle(self):
        for _ in range(100):
            if not any(t.is_alive() for t in self.app.state.jobs._running.values()):
                return
            time.sleep(0.05)
        self.fail("the step never finished")

    def test_lists_the_five_steps_and_marks_the_password_field_secret(self):
        steps = self.steps()
        self.assertEqual([s["id"] for s in steps], ["aci_password", "bootstrap", "credentials", "nd_key", "lab_check"])
        self.assertEqual([s["env_key"] for s in steps], ["APIC_PASSWORD", "", "", "ND_API_KEY", ""])
        self.assertEqual([s["secret"] for s in steps], [True, False, False, False, False])

    def test_saves_the_two_manual_settings_without_echoing_them(self):
        r = self.post("/api/env", {"key": "APIC_PASSWORD", "value": SECRET})
        self.assertEqual(r.status_code, 200)
        self.assertNotIn(SECRET, r.text)
        self.assertEqual(r.json()["characters"], len(SECRET))
        self.assertEqual(core.values()["APIC_PASSWORD"], SECRET)
        self.assertNotIn(SECRET, self.client.get("/api/steps").text)

    def test_other_settings_and_bad_values_are_refused(self):
        for key in ("LLM_APP_KEY", "APIC_URL", "INTERSIGHT_KEY_ID", ""):
            self.assertEqual(self.post("/api/env", {"key": key, "value": "x"}).status_code, 400, key)
        for value in ("", "   ", "a\nb"):
            self.assertEqual(self.post("/api/env", {"key": "ND_API_KEY", "value": value}).status_code, 400)
        self.assertEqual(self.post("/api/env", {"key": "ND_API_KEY", "value": "x" * 5000}).status_code, 422)

    def test_run_reports_its_result(self):
        row = {"ok": True, "name": "Nexus Dash.", "detail": "built-in MCP server answered with 10 tools"}
        self.write_env(ND_URL="https://x", ND_USER="admin", ND_API_KEY="test-key")
        with mock.patch.object(core, "run_check", return_value=[row]):
            self.assertEqual(self.post("/api/steps/nd_key/run").status_code, 202)
            self.wait_idle()
        nd = next(s for s in self.steps() if s["id"] == "nd_key")
        self.assertEqual(nd["state"], "done")
        self.assertIn("answered with 10 tools", nd["message"]["detail"])

    def test_a_running_step_is_not_started_twice(self):
        gate = threading.Event()
        self.write_env(ND_URL="https://x", ND_USER="admin", ND_API_KEY="test-key")
        slow = lambda only="", timeout=300: (gate.wait(5) and [{"ok": True, "name": "n", "detail": "ok"}])  # noqa: E731
        with mock.patch.object(core, "run_check", side_effect=slow):
            self.assertEqual(self.post("/api/steps/nd_key/run").status_code, 202)
            second = self.post("/api/steps/nd_key/run")
            state = next(s for s in self.steps() if s["id"] == "nd_key")["state"]
            gate.set()
            self.wait_idle()
        self.assertEqual((second.status_code, state), (409, "running"))

    def test_an_error_in_a_step_is_shown_not_raised(self):
        self.write_env(ND_URL="https://x", ND_USER="admin", ND_API_KEY="test-key")
        with mock.patch.object(core, "run_check", side_effect=RuntimeError("boom")):
            self.post("/api/steps/nd_key/run")
            self.wait_idle()
        nd = next(s for s in self.steps() if s["id"] == "nd_key")
        self.assertIn("boom", nd["message"]["detail"])

    def test_unknown_step_is_404(self):
        self.assertEqual(self.post("/api/steps/nope/run").status_code, 404)

    def test_fabric_numbers(self):
        self.write_bootstrap_status(state="done", message="Fabric is up", registered=4, active=4, pending=0,
                                    started=time.time() - 400)
        fab = self.client.get("/api/fabric").json()
        self.assertEqual((fab["state"], fab["registered"], fab["active"], fab["pending"]), ("done", 4, 4, 0))
        self.assertIn("4 switches", fab["detail"])

    def test_fabric_before_it_starts(self):
        fab = self.client.get("/api/fabric").json()
        self.assertEqual((fab["state"], fab["registered"]), ("pending", 0))

    def test_audit_log_newest_first(self):
        agent_core.audit({"tool": "first", "status": "ok"})
        agent_core.audit({"tool": "second", "status": "denied"})
        rows = self.client.get("/api/audit").json()
        self.assertEqual([r["tool"] for r in rows], ["second", "first"])


# ===================================================================
# the chat
# ===================================================================

class Chat(AppCase):
    def test_hello_lists_servers_and_tools(self):
        with self.connect() as ws:
            hello, _ = self.until(ws, "hello")
            if not hello["ready"]:
                hello, _ = self.until(ws, "ready")
        self.assertTrue(hello["ready"])
        self.assertEqual(hello["servers"][0]["server"], "aci")
        kinds = {t["name"]: t["kind"] for t in hello["tools"]}
        self.assertEqual(kinds, {"get_thing": "read", "make_thing": "write"})

    def test_a_question_streams_tool_cards_and_the_answer(self):
        self.replies += [fakes.call("get_thing", {"x": 1}), fakes.say("All good.")]
        with self.connect() as ws:
            self.ready_socket(ws)
            ws.send_json({"type": "ask", "text": "how is it?"})
            _, seen = self.until(ws, "answer")
            idle, _ = self.until(ws, "busy")          # busy true came first; wait for the false one
            while idle["busy"]:
                idle, _ = self.until(ws, "busy")
        types = [m["type"] for m in seen]
        self.assertLess(types.index("user"), types.index("tool_call"))
        self.assertLess(types.index("tool_call"), types.index("tool_result"))
        self.assertLess(types.index("tool_result"), types.index("answer"))
        call = next(m for m in seen if m["type"] == "tool_call")
        self.assertEqual((call["server"], call["tool"], call["kind"], call["args"]), ("aci", "get_thing", "read", {"x": 1}))
        self.assertEqual(seen[-1]["content"], "All good.")
        self.assertEqual(self.tool_session.calls, [("get_thing", {"x": 1})])
        self.assertEqual([r["tool"] for r in self.client.get("/api/audit").json()], ["get_thing"])

    def test_a_reloaded_page_gets_the_conversation_back(self):
        self.replies += [fakes.say("Hello there.")]
        with self.connect() as ws:
            self.ready_socket(ws)
            ws.send_json({"type": "ask", "text": "hi"})
            self.until(ws, "answer")
        with self.connect() as ws:
            hello, _ = self.until(ws, "hello")
        self.assertEqual([m["type"] for m in hello["transcript"]], ["user", "answer"])

    def test_reset_clears_the_conversation(self):
        self.replies += [fakes.say("one")]
        with self.connect() as ws:
            self.ready_socket(ws)
            ws.send_json({"type": "ask", "text": "hi"})
            self.until(ws, "answer")
            ws.send_json({"type": "reset"})
            self.until(ws, "reset")
        self.assertEqual(len(self.agents[0].messages), 1)
        with self.connect() as ws:
            hello, _ = self.until(ws, "hello")
        self.assertEqual(hello["transcript"], [])

    def test_a_model_error_is_shown(self):
        with self.connect() as ws:
            self.ready_socket(ws)
            self.agents[0].llm.chat = mock.Mock(side_effect=RuntimeError("LLM HTTP 500"))
            ws.send_json({"type": "ask", "text": "hi"})
            err, _ = self.until(ws, "error")
        self.assertEqual(err["message"], "LLM HTTP 500")

    def test_garbage_messages_do_not_break_the_socket(self):
        self.replies += [fakes.say("still here")]
        with self.connect() as ws:
            self.ready_socket(ws)
            ws.send_text("not json")
            self.until(ws, "notice")
            ws.send_json({"type": "nonsense"})
            ws.send_json({"type": "ask", "text": ""})
            ws.send_json({"type": "ask", "text": "hi"})
            self.until(ws, "answer")

    def test_restart_starts_the_tool_servers_again(self):
        with self.connect() as ws:
            self.ready_socket(ws)
            ws.send_json({"type": "restart"})
            self.until(ws, "reset")
            self.until(ws, "ready")
        self.assertEqual(len(self.agents), 2)


# ===================================================================
# approvals
# ===================================================================

class Approvals(AppCase):
    def ask_write(self, ws):
        self.replies += [fakes.call("make_thing", {"name": "t1"}, cid="w1"), fakes.say("Created it.")]
        ws.send_json({"type": "ask", "text": "make a thing"})
        ev, _ = self.until(ws, "approval_needed")
        self.assertEqual((ev["tool"], ev["args"], ev["id"]), ("make_thing", {"name": "t1"}, "w1"))
        return ev

    def test_the_tool_waits_and_runs_after_approve(self):
        with self.connect() as ws:
            self.ready_socket(ws)
            self.ask_write(ws)
            time.sleep(0.2)
            self.assertEqual(self.tool_session.calls, [])            # nothing ran while it waits
            ws.send_json({"type": "approve", "id": "w1", "allow": True})
            res, _ = self.until(ws, "tool_result")
            self.until(ws, "answer")
        self.assertEqual(res["status"], "ok")
        self.assertEqual(self.tool_session.calls, [("make_thing", {"name": "t1"})])

    def test_deny_means_the_tool_never_runs_and_the_model_is_told(self):
        with self.connect() as ws:
            self.ready_socket(ws)
            self.ask_write(ws)
            ws.send_json({"type": "approve", "id": "w1", "allow": False})
            res, _ = self.until(ws, "tool_result")
            self.until(ws, "answer")
        self.assertEqual(res["status"], "denied")
        self.assertEqual(self.tool_session.calls, [])
        told = [m for m in self.agents[0].llm.seen[1] if m["role"] == "tool"][0]["content"]
        self.assertIn("denied", told)
        self.assertEqual([r["status"] for r in agent_core.read_audit()], ["denied"])

    def test_an_answer_for_the_wrong_call_does_nothing(self):
        self.approval_timeout = 0.6
        self.app.state.session.approval_timeout = 0.6
        with self.connect() as ws:
            self.ready_socket(ws)
            self.ask_write(ws)
            ws.send_json({"type": "approve", "id": "someone-else", "allow": True})
            res, _ = self.until(ws, "tool_result")
        self.assertEqual(res["status"], "denied")                    # timed out, so denied
        self.assertEqual(self.tool_session.calls, [])

    def test_an_approve_sent_before_the_question_cannot_be_banked(self):
        self.app.state.session.approval_timeout = 0.6
        with self.connect() as ws:
            self.ready_socket(ws)
            ws.send_json({"type": "approve", "id": "w1", "allow": True})    # nobody asked yet
            self.ask_write(ws)
            res, _ = self.until(ws, "tool_result")
        self.assertEqual(res["status"], "denied")
        self.assertEqual(self.tool_session.calls, [])

    def test_no_answer_in_time_is_a_deny(self):
        self.app.state.session.approval_timeout = 0.4
        with self.connect() as ws:
            self.ready_socket(ws)
            self.ask_write(ws)
            res, _ = self.until(ws, "tool_result")
        self.assertEqual(res["status"], "denied")
        self.assertEqual(self.tool_session.calls, [])

    def test_an_answer_cannot_be_used_twice(self):
        self.replies += [fakes.call("make_thing", cid="w1"), fakes.call("make_thing", cid="w2"), fakes.say("done")]
        with self.connect() as ws:
            self.ready_socket(ws)
            ws.send_json({"type": "ask", "text": "twice"})
            self.until(ws, "approval_needed")
            ws.send_json({"type": "approve", "id": "w1", "allow": True})
            ws.send_json({"type": "approve", "id": "w1", "allow": True})    # a repeat, for a call that is over
            nxt, _ = self.until(ws, "approval_needed")                       # the second call must ask again
            self.assertEqual(nxt["id"], "w2")
            time.sleep(0.2)
            self.assertEqual(len(self.tool_session.calls), 1)
            ws.send_json({"type": "approve", "id": "w2", "allow": False})
            self.until(ws, "answer")
        self.assertEqual(len(self.tool_session.calls), 1)

    def test_a_second_page_can_answer_and_a_reload_sees_the_pending_question(self):
        with self.connect() as ws:
            self.ready_socket(ws)
            self.ask_write(ws)
            with self.connect() as second:
                hello, _ = self.until(second, "hello")
                self.assertEqual(hello["pending"], ["w1"])
                self.assertTrue(hello["busy"])
                second.send_json({"type": "approve", "id": "w1", "allow": True})
                self.until(second, "answer")
        self.assertEqual(len(self.tool_session.calls), 1)

    def test_stop_denies_the_pending_tool_and_forgets_the_question(self):
        with self.connect() as ws:
            self.ready_socket(ws)
            self.ask_write(ws)
            ws.send_json({"type": "stop"})
            self.until(ws, "stopped")
            self.assertEqual(self.tool_session.calls, [])
            self.assertEqual(len(self.agents[0].messages), 1)        # back to just the system prompt
            self.replies[:] = [fakes.say("next question works")]       # drop what the stopped question left queued
            ws.send_json({"type": "ask", "text": "again"})
            ans, _ = self.until(ws, "answer")
        self.assertEqual(ans["content"], "next question works")

    def test_auto_approve_is_off_so_writes_always_ask(self):
        with self.connect() as ws:
            self.ready_socket(ws)
            ev = self.ask_write(ws)
            ws.send_json({"type": "approve", "id": ev["id"], "allow": False})
            self.until(ws, "answer")


if __name__ == "__main__":
    unittest.main(verbosity=1)
