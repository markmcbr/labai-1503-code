"""
test_ui_app.py - offline checks of the lab web page (ui/app).

    python tests/test_ui_app.py

The page's server runs in-process with a temporary folder behind it, and a fake model and
fake tool session stand in for the real ones. Covers:
  - the access link, the cookie, and that nothing works without it
  - open mode (no token): the plain address works, but only by IP address or an expected name
  - same-site checks on every change and on the chat socket
  - the setup routes: steps, saving the two settings, running a step, fabric numbers
  - the chat: answers, tool cards, the audit log, reload, stop and reset
  - approvals: a write tool never runs until an Approve arrives for that very call,
    a deny or a timeout means it does not run, and an answer sent early or for the
    wrong call does nothing
"""
from __future__ import annotations

import json
import os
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
    open_access = False          # True: no token, the plain address works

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

        self.app = create_app(TOKEN, agent_factory=factory, approval_timeout=self.approval_timeout,
                              open_access=self.open_access, allowed_hosts=["testserver"])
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


class OpenAccess(AppCase):
    """LAB_UI_ACCESS=open: the plain address works with no token, but not from anywhere."""
    open_access = True

    def anon(self, base_url="http://testserver"):
        return TestClient(self.app, base_url=base_url)

    def test_the_plain_address_works_with_no_token_and_sets_no_cookie(self):
        anon = self.anon()
        for path in ("/", "/api/steps", "/api/fabric", "/api/audit"):
            r = anon.get(path)
            self.assertEqual(r.status_code, 200, path)
            self.assertNotIn("set-cookie", r.headers, path)

    def test_an_old_link_with_a_token_just_opens_the_page(self):
        r = self.anon().get("/?t=anything", follow_redirects=False)
        self.assertEqual(r.status_code, 200)

    def test_changes_still_need_the_same_site_origin(self):
        anon = self.anon()
        body = {"key": "APIC_PASSWORD", "value": SECRET}
        for headers in ({}, {"origin": "http://evil.example"}, {"origin": "http://testserver.evil.example"}):
            self.assertEqual(anon.post("/api/env", json=body, headers=headers).status_code, 403, headers)
        self.assertNotIn(SECRET, (self.tmp / ".env").read_text())
        self.assertEqual(anon.post("/api/env", json=body, headers=ORIGIN).status_code, 200)

    def test_a_name_the_lab_does_not_expect_is_refused_even_with_a_matching_origin(self):
        """DNS rebinding: a page on evil.example points that name at the VM. Host and Origin
        then agree, so only the host check stops it."""
        evil = self.anon("http://evil.example:8080")
        self.assertEqual(evil.get("/").status_code, 403)
        self.assertEqual(evil.get("/api/audit").status_code, 403)
        r = evil.post("/api/env", json={"key": "APIC_PASSWORD", "value": SECRET},
                      headers={"origin": "http://evil.example:8080"})
        self.assertEqual(r.status_code, 403)
        self.assertNotIn(SECRET, (self.tmp / ".env").read_text())
        with self.assertRaises(WebSocketDisconnect):
            with evil.websocket_connect("/ws/agent", headers={"origin": "http://evil.example:8080"}):
                pass

    def test_ip_addresses_and_the_expected_names_are_accepted(self):
        for base_url in ("http://198.18.134.51:8080", "http://10.0.0.5", "http://[::1]:8080",
                         "http://localhost:8080", "http://testserver"):
            self.assertEqual(self.anon(base_url).get("/").status_code, 200, base_url)

    def test_the_chat_socket_works_without_a_cookie_but_only_from_this_site(self):
        anon = self.anon()
        with anon.websocket_connect("/ws/agent", headers=ORIGIN) as ws:
            hello, _ = self.until(ws, "hello")
            self.assertIn("servers", hello)
        for headers in ({}, {"origin": "http://evil.example"}):
            with self.assertRaises(WebSocketDisconnect):
                with anon.websocket_connect("/ws/agent", headers=headers):
                    pass

    def test_the_default_still_needs_the_token(self):
        """Not passing open_access keeps the locked-down behaviour."""
        locked = TestClient(create_app(TOKEN, agent_factory=lambda approver: None), base_url="http://testserver")
        self.assertEqual(locked.get("/").status_code, 401)
        self.assertEqual(locked.get("/api/steps").status_code, 401)


class Reports(AppCase):
    """The Reports tab: list and open the files the agent builds in reports/."""

    def setUp(self):
        super().setUp()
        self.reports = self.tmp / "reports"
        p = mock.patch.object(app_server, "REPORTS", self.reports)
        p.start()
        self.addCleanup(p.stop)

    def make(self, name, text="x", mtime=None):
        self.reports.mkdir(exist_ok=True)
        path = self.reports / name
        path.write_text(text)
        if mtime:
            os.utime(path, (mtime, mtime))
        return path

    def test_no_reports_folder_is_an_empty_list(self):
        r = self.client.get("/api/reports")
        self.assertEqual((r.status_code, r.json()), (200, []))

    def test_lists_html_and_pdf_newest_first_and_nothing_else(self):
        self.make("old-report.html", mtime=1_000_000)
        self.make("new-report.html", "<p>hi</p>", mtime=2_000_000)
        self.make("dashboard.pdf", mtime=1_500_000)
        for hidden in (".dashboard.json", ".browser-profile", "notes.txt", "..html", "-bad.html", "a b.html"):
            self.make(hidden)
        (self.reports / ".snapshots").mkdir()
        (self.reports / "folder.html").mkdir()
        rows = self.client.get("/api/reports").json()
        self.assertEqual([r["name"] for r in rows], ["new-report.html", "dashboard.pdf", "old-report.html"])
        self.assertEqual((rows[0]["kind"], rows[0]["size"]), ("html", len("<p>hi</p>")))

    def test_a_report_is_shown_with_nothing_in_it_able_to_run(self):
        self.make("r.html", "<h1>Report</h1><script>document.title='pwned'</script>")
        r = self.client.get("/reports/r.html")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.headers["content-type"].startswith("text/html"))
        csp = r.headers["content-security-policy"]
        self.assertIn("default-src 'none'", csp)
        self.assertIn("sandbox", csp)
        self.assertNotIn("script-src", csp)
        self.assertEqual(r.headers["x-content-type-options"], "nosniff")
        self.assertEqual(r.headers["x-frame-options"], "DENY")
        self.assertIn("<h1>Report</h1>", r.text)

    def test_a_pdf_is_a_download(self):
        self.make("r.pdf", "%PDF-1.4")
        r = self.client.get("/reports/r.pdf")
        self.assertEqual(r.headers["content-type"], "application/pdf")
        self.assertEqual(r.headers["content-disposition"], "attachment")

    def test_other_files_and_ways_out_of_the_folder_are_not_found(self):
        self.make("r.html")
        (self.tmp / "secret.html").write_text("outside")
        self.make(".dashboard.json", "{}")
        self.make("notes.txt")
        for path in ("/reports/nope.html", "/reports/.dashboard.json", "/reports/notes.txt", "/reports/..%2fsecret.html",
                     "/reports/%2e%2e/secret.html", "/reports/../secret.html", "/reports/r.html/..", "/reports/.env",
                     "/reports/", "/reports"):
            self.assertEqual(self.client.get(path).status_code, 404, path)

    def test_a_link_to_a_file_outside_the_folder_is_not_followed(self):
        outside = self.tmp / "outside.html"
        outside.write_text("private")
        self.reports.mkdir()
        (self.reports / "leak.html").symlink_to(outside)
        self.assertEqual(self.client.get("/reports/leak.html").status_code, 404)
        self.assertEqual(self.client.get("/api/reports").json(), [])

    def test_the_access_link_is_needed_in_token_mode(self):
        self.make("r.html")
        anon = TestClient(self.app, base_url="http://testserver")
        self.assertEqual(anon.get("/api/reports").status_code, 401)
        self.assertEqual(anon.get("/reports/r.html").status_code, 401)

    def test_the_page_has_a_reports_tab_and_turns_report_paths_into_links(self):
        html = (Path(app_server.STATIC) / "index.html").read_text()
        js = (Path(app_server.STATIC) / "app.js").read_text()
        self.assertIn('data-tab="reports"', html)
        self.assertIn('id="tab-reports"', html)
        self.assertIn("/api/reports", js)
        self.assertIn("linkReports", js)


class MainStartup(unittest.TestCase):
    """app.main: the address it writes and prints, for each LAB_UI_ACCESS setting."""

    def run_main(self, env):
        from app import main as app_main
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "logs" / "ui-access.txt"
            with mock.patch.dict("os.environ", env, clear=False), \
                    mock.patch.object(app_main, "access_file", return_value=path), \
                    mock.patch.object(app_main.uvicorn, "run") as run:
                for k in ("LAB_UI_ACCESS", "LAB_UI_HOSTS", "LAB_UI_TOKEN"):
                    if k not in env:
                        os.environ.pop(k, None)
                app_main.main()
            return path.read_text().strip(), run.call_args[0][0]

    def test_open_mode_writes_the_plain_address_and_serves_without_a_token(self):
        link, app = self.run_main({"LAB_UI_ACCESS": "open", "LAB_UI_ADDRESS": "198.18.134.51"})
        self.assertEqual(link, "http://198.18.134.51:8080")
        self.assertEqual(TestClient(app, base_url="http://198.18.134.51:8080").get("/api/steps").status_code, 200)

    def test_open_mode_accepts_extra_names_from_lab_ui_hosts(self):
        _, app = self.run_main({"LAB_UI_ACCESS": "open", "LAB_UI_ADDRESS": "198.18.134.51",
                                "LAB_UI_HOSTS": "dcai-agent.lab, other.lab"})
        self.assertEqual(TestClient(app, base_url="http://dcai-agent.lab:8080").get("/").status_code, 200)
        self.assertEqual(TestClient(app, base_url="http://evil.example:8080").get("/").status_code, 403)

    def test_the_default_is_the_token_link(self):
        link, app = self.run_main({"LAB_UI_ADDRESS": "198.18.134.51", "LAB_UI_TOKEN": "tok-123"})
        self.assertEqual(link, "http://198.18.134.51:8080/?t=tok-123")
        self.assertEqual(TestClient(app, base_url="http://198.18.134.51:8080").get("/api/steps").status_code, 401)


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
