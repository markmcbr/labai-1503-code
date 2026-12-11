"""
test_lab_setup.py - offline checks of the attendee setup steps (scripts/lab_setup_core.py).

    python tests/test_lab_setup.py

No real systems and no real credentials: every value below is made up, a small fake
server plays the APIC, and the files the steps read and write live in a temporary folder.
Covers: step status for unset, placeholder and entered values, saved test results that
drop when a value changes, the bootstrap status file, the guard against starting the
bootstrap twice, the credentials import (names only, never values), the lab check wait,
and what the checklist screen picks as the next step.
"""
from __future__ import annotations

import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import bootstrap_aci_fabric as bootstrap  # noqa: E402
import env_setup  # noqa: E402
import lab_setup_core as core  # noqa: E402
import lab_start  # noqa: E402

GOOD_PASSWORD = "good-password"
APP_KEY, BASIC, ND_KEY = "test-app-key-123", "dGVzdDp0ZXN0LWJhc2lj", "test-nd-key-456"


class FakeApic(BaseHTTPRequestHandler):
    """Accepts one password and answers 401 to every other."""

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        pwd = body.get("aaaUser", {}).get("attributes", {}).get("pwd")
        self.send_response(200 if pwd == GOOD_PASSWORD else 401)
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *args):
        pass


class SetupCase(unittest.TestCase):
    """Points the steps at a temporary folder, so nothing real is read or written."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        logs = self.tmp / "logs"
        logs.mkdir()
        for target, name, value in [
            (core, "ROOT", self.tmp), (core, "ENV", self.tmp / ".env"), (core, "LOGS", logs),
            (core, "BOOTSTRAP_STATUS", logs / "bootstrap-status.json"),
            (core, "BOOTSTRAP_LOG", logs / "bootstrap.log"), (core, "STATE_FILE", logs / "setup-state.json"),
            (env_setup, "ROOT", self.tmp), (env_setup, "ENV", self.tmp / ".env"),
        ]:
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def write_env(self, **settings):
        (self.tmp / ".env").write_text("".join(f"{k}={v}\n" for k, v in settings.items()), encoding="utf-8")

    def write_bootstrap_status(self, **fields):
        core.BOOTSTRAP_STATUS.write_text(json.dumps({"updated": time.time(), **fields}), encoding="utf-8")

    def serve_apic(self):
        server = HTTPServer(("127.0.0.1", 0), FakeApic)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)      # runs first: stop serving, then close the socket
        return f"http://127.0.0.1:{server.server_port}"


class AciPasswordStep(SetupCase):
    def test_placeholder_is_pending_and_asks_for_the_edit(self):
        self.write_env(APIC_URL="https://x", APIC_USER="admin", APIC_PASSWORD="CHANGE-ME")
        step = core.steps()[0]
        self.assertEqual(step.status().state, core.PENDING)
        self.assertTrue(step.edit_needed())

    def test_entered_password_waits_for_its_test(self):
        self.write_env(APIC_URL="https://x", APIC_USER="admin", APIC_PASSWORD="whatever")
        step = core.steps()[0]
        self.assertEqual(step.status().state, core.PENDING)
        self.assertFalse(step.edit_needed())

    def test_good_password_is_done_and_starts_the_bootstrap(self):
        self.write_env(APIC_URL=self.serve_apic(), APIC_USER="admin", APIC_PASSWORD=GOOD_PASSWORD)
        with mock.patch.object(core, "start_bootstrap",
                               return_value=core.Status(core.RUNNING, "started")) as start:
            result = core.steps()[0].action()
        self.assertEqual(result.state, core.DONE)
        start.assert_called_once()
        self.assertEqual(core.steps()[0].status().state, core.DONE)

    def test_wrong_password_fails_clearly_and_starts_nothing(self):
        self.write_env(APIC_URL=self.serve_apic(), APIC_USER="admin", APIC_PASSWORD="nope")
        with mock.patch.object(core, "start_bootstrap") as start:
            result = core.steps()[0].action()
        self.assertEqual(result.state, core.FAILED)
        self.assertIn("rejected", result.detail)
        start.assert_not_called()
        self.assertEqual(core.steps()[0].status().state, core.FAILED)

    def test_a_saved_result_is_dropped_when_the_password_changes(self):
        self.write_env(APIC_URL=self.serve_apic(), APIC_USER="admin", APIC_PASSWORD="nope")
        core.steps()[0].action()
        self.assertEqual(core.steps()[0].status().state, core.FAILED)
        self.write_env(APIC_URL=self.serve_apic(), APIC_USER="admin", APIC_PASSWORD="nope-again")
        self.assertEqual(core.steps()[0].status().state, core.PENDING)

    def test_unreachable_apic_says_so(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]          # nothing listens here once the socket closes
        self.write_env(APIC_URL=f"http://127.0.0.1:{port}", APIC_USER="admin", APIC_PASSWORD="x")
        ok, message = core.test_apic_login()
        self.assertFalse(ok)
        self.assertIn("Cannot reach the APIC", message)

    def test_status_text_never_holds_the_password(self):
        self.write_env(APIC_URL=self.serve_apic(), APIC_USER="admin", APIC_PASSWORD="secret-pw-777")
        with mock.patch.object(core, "start_bootstrap"):
            result = core.steps()[0].action()
        text = json.dumps([result.detail, core.steps()[0].status().detail,
                           (core.STATE_FILE.read_text() if core.STATE_FILE.exists() else "")])
        self.assertNotIn("secret-pw-777", text)


class BootstrapStatus(SetupCase):
    def test_nothing_yet_is_pending(self):
        self.assertEqual(core.bootstrap_status().state, core.PENDING)

    def test_running_shows_counts(self):
        self.write_bootstrap_status(state="running", pid=os.getpid(), started=time.time(),
                                    registered=3, active=1, pending=2)
        st = core.bootstrap_status()
        self.assertEqual(st.state, core.RUNNING)
        self.assertIn("1 of 3", st.detail)
        self.assertIn("2 waiting", st.detail)

    def test_running_but_the_process_is_gone_is_failed(self):
        gone = subprocess.Popen([sys.executable, "-c", "pass"])
        gone.wait()
        self.write_bootstrap_status(state="running", pid=gone.pid, registered=1, active=0, pending=0)
        st = core.bootstrap_status()
        self.assertEqual(st.state, core.FAILED)
        self.assertIn("stopped unexpectedly", st.detail)

    def test_done_and_failed(self):
        self.write_bootstrap_status(state="done", message="Fabric is up", registered=4, active=4)
        self.assertEqual(core.bootstrap_status().state, core.DONE)
        self.write_bootstrap_status(state="failed", message="Timed out", registered=1, active=0)
        st = core.bootstrap_status()
        self.assertEqual((st.state, "Timed out" in st.detail), (core.FAILED, True))

    def test_the_script_writes_the_file_and_a_dry_run_does_not(self):
        with mock.patch.object(bootstrap, "STATUS_FILE", core.BOOTSTRAP_STATUS):
            bootstrap.write_status("running", "hello", registered=2, active=1, pending=0)
            data = json.loads(core.BOOTSTRAP_STATUS.read_text())
            self.assertEqual((data["state"], data["registered"], data["pid"]), ("running", 2, os.getpid()))
            core.BOOTSTRAP_STATUS.unlink()
            with mock.patch.object(bootstrap, "_write_status_file", False):
                bootstrap.write_status("running", "dry run")
            self.assertFalse(core.BOOTSTRAP_STATUS.exists())


class StartBootstrap(SetupCase):
    def test_already_running_is_not_started_twice(self):
        self.write_env(APIC_URL="https://x", APIC_USER="admin", APIC_PASSWORD="x")
        self.write_bootstrap_status(state="running", pid=os.getpid(), registered=0, active=0, pending=0)
        with mock.patch.object(subprocess, "Popen", side_effect=AssertionError("started twice")), \
                mock.patch.object(core, "test_apic_login", side_effect=AssertionError("tested twice")):
            self.assertEqual(core.start_bootstrap().state, core.RUNNING)

    def test_finished_is_not_started_again(self):
        self.write_bootstrap_status(state="done", registered=4, active=4)
        with mock.patch.object(subprocess, "Popen", side_effect=AssertionError("started again")):
            self.assertEqual(core.start_bootstrap().state, core.DONE)

    def test_write_mode_off_is_explained(self):
        self.write_env(APIC_URL="https://x", APIC_USER="admin", APIC_PASSWORD="x", ACI_WRITE_MODE="off")
        with mock.patch.object(subprocess, "Popen", side_effect=AssertionError("started")):
            st = core.start_bootstrap()
        self.assertEqual(st.state, core.FAILED)
        self.assertIn("ACI_WRITE_MODE", st.detail)

    def test_wrong_login_stops_before_starting(self):
        self.write_env(APIC_URL=self.serve_apic(), APIC_USER="admin", APIC_PASSWORD="nope")
        with mock.patch.object(subprocess, "Popen", side_effect=AssertionError("started")):
            self.assertEqual(core.start_bootstrap().state, core.FAILED)

    def test_a_good_login_starts_one_process_and_marks_it_running(self):
        self.write_env(APIC_URL=self.serve_apic(), APIC_USER="admin", APIC_PASSWORD=GOOD_PASSWORD)
        fake = mock.Mock(pid=os.getpid())
        with mock.patch.object(subprocess, "Popen", return_value=fake) as popen:
            first = core.start_bootstrap()
            second = core.start_bootstrap()
        self.assertEqual((first.state, second.state), (core.RUNNING, core.RUNNING))
        self.assertEqual(popen.call_count, 1)
        self.assertTrue(str(popen.call_args[0][0][1]).endswith("bootstrap_aci_fabric.py"))

    def start_args(self, **extra):
        self.write_env(APIC_URL=self.serve_apic(), APIC_USER="admin", APIC_PASSWORD=GOOD_PASSWORD, **extra)
        with mock.patch.object(subprocess, "Popen", return_value=mock.Mock(pid=os.getpid())) as popen:
            core.start_bootstrap()
        return popen.call_args[0][0][2:]            # after python and the script

    def test_the_bootstrap_stops_once_the_labs_four_switches_are_active(self):
        self.assertEqual(self.start_args(), ["--expect", "4"])

    def test_the_expected_switch_count_can_be_changed_or_switched_off_in_env(self):
        self.assertEqual(self.start_args(ACI_EXPECT_SWITCHES="6"), ["--expect", "6"])
        BOOTSTRAP = core.BOOTSTRAP_STATUS
        BOOTSTRAP.unlink(missing_ok=True)
        self.assertEqual(self.start_args(ACI_EXPECT_SWITCHES="0"), [])
        BOOTSTRAP.unlink(missing_ok=True)
        self.assertEqual(self.start_args(ACI_EXPECT_SWITCHES="many"), ["--expect", "4"])

    def test_the_bootstrap_gets_the_password_in_the_file_not_a_stale_one(self):
        """The web page loads .env when it starts, while the password is still CHANGE-ME."""
        self.write_env(APIC_URL=self.serve_apic(), APIC_USER="admin", APIC_PASSWORD=GOOD_PASSWORD)
        with mock.patch.dict(os.environ, {"APIC_PASSWORD": "CHANGE-ME"}), \
                mock.patch.object(subprocess, "Popen", return_value=mock.Mock(pid=os.getpid())) as popen:
            core.start_bootstrap()
        self.assertEqual(popen.call_args.kwargs["env"]["APIC_PASSWORD"], GOOD_PASSWORD)


class CredentialsStep(SetupCase):
    def make_file(self):
        path = self.tmp / "lab-credentials.txt"
        path.write_text("\n".join([
            "# test credentials", f"LLM_BASIC_AUTH={BASIC}", f"LLM_APP_KEY={APP_KEY}",
            "INTERSIGHT_KEY_ID=test-key-id", "ND_PASSWORD=not-an-env-setting",
            "# -----BEGIN RSA PRIVATE KEY-----", "# ...", "# -----END RSA PRIVATE KEY-----", "",
            "-----BEGIN RSA PRIVATE KEY-----", "dGVzdA==", "-----END RSA PRIVATE KEY-----", ""]), encoding="utf-8")
        return path

    def test_import_fills_env_and_shows_names_only(self):
        self.write_env(LLM_APP_KEY="CHANGE-ME", LLM_BASIC_AUTH="CHANGE-ME", INTERSIGHT_KEY_ID="CHANGE-ME",
                       INTERSIGHT_SECRET_KEY_FILE="keys/intersight.pem")
        self.assertEqual(core.credentials_status().state, core.PENDING)
        with mock.patch.dict(os.environ, {"LAB_CREDENTIALS_FILE": str(self.make_file())}):
            result = core.steps()[2].action()
        self.assertEqual(result.state, core.DONE, result.detail)
        env = core.values()
        self.assertEqual((env["LLM_APP_KEY"], env["INTERSIGHT_KEY_ID"]), (APP_KEY, "test-key-id"))
        self.assertTrue((self.tmp / "keys" / "intersight.pem").exists())
        shown = "\n".join([result.detail, *result.lines])
        for secret in (APP_KEY, BASIC, "not-an-env-setting", "dGVzdA=="):
            self.assertNotIn(secret, shown)
        self.assertIn("LLM_APP_KEY", shown)
        self.assertEqual(core.credentials_status().state, core.DONE)

    def test_missing_file_is_a_clear_failure(self):
        self.write_env(LLM_APP_KEY="CHANGE-ME")
        with mock.patch.dict(os.environ, {"LAB_CREDENTIALS_FILE": str(self.tmp / "nope.txt")}):
            with mock.patch.object(core, "CREDENTIALS_DEFAULT", str(self.tmp / "also-nope.txt")), \
                    mock.patch.object(core, "CREDENTIALS_LINUX", str(self.tmp / "also-nope-2.txt")):
                result = core.steps()[2].action()
        self.assertEqual(result.state, core.FAILED)
        self.assertIn("not found", result.detail)

    def test_status_names_what_is_missing_but_never_values(self):
        self.write_env(LLM_APP_KEY=APP_KEY, LLM_BASIC_AUTH="CHANGE-ME", INTERSIGHT_KEY_ID="CHANGE-ME")
        st = core.credentials_status()
        self.assertIn("LLM_BASIC_AUTH", st.detail)
        self.assertIn("INTERSIGHT_KEY_ID", st.detail)
        self.assertNotIn(APP_KEY, st.detail)


class NdKeyAndLabCheck(SetupCase):
    def test_nd_key_placeholder_then_tested_result(self):
        self.write_env(ND_URL="https://x", ND_USER="admin", ND_API_KEY="CHANGE-ME")
        step = core.steps()[3]
        self.assertTrue(step.edit_needed())
        self.write_env(ND_URL="https://x", ND_USER="admin", ND_API_KEY=ND_KEY)
        self.assertEqual(step.status().state, core.PENDING)
        row = {"ok": True, "name": "Nexus Dash.", "detail": "built-in MCP server answered with 10 tools"}
        with mock.patch.object(core, "run_check", return_value=[row]):
            self.assertEqual(step.action().state, core.DONE)
        self.assertEqual(step.status().state, core.DONE)
        self.write_env(ND_URL="https://x", ND_USER="admin", ND_API_KEY="different")
        self.assertEqual(step.status().state, core.PENDING)

    def test_lab_check_waits_for_the_fabric(self):
        self.write_bootstrap_status(state="running", pid=os.getpid(), registered=2, active=1, pending=0)
        with mock.patch.object(core, "run_check", side_effect=AssertionError("ran too early")):
            result = core.steps()[4].action()
        self.assertEqual(result.state, core.BLOCKED)
        self.assertIn("still being built", result.detail)

    def test_lab_check_reports_each_line(self):
        rows = [{"ok": True, "name": "Intersight", "detail": "12 servers visible"},
                {"ok": False, "name": "ACI (APIC)", "detail": "APIC answers, but no leaves"}]
        with mock.patch.object(core, "run_check", return_value=rows):
            result = core.steps()[4].action()
        self.assertEqual(result.state, core.FAILED)
        self.assertIn("1 of 2 failed", result.detail)
        self.assertEqual(len(result.lines), 2)
        self.assertEqual(core.steps()[4].status().state, core.FAILED)

    def test_run_check_reads_the_check_output(self):
        out = ("Checking lab systems...\n\n  PASS  .env         all values set\n"
               "  FAIL  ACI (APIC)   RuntimeError: no leaves\n\nFix the FAIL lines, then re-run.\n")
        done = subprocess.CompletedProcess([], 1, stdout=out, stderr="")
        with mock.patch.object(subprocess, "run", return_value=done):
            rows = core.run_check()
        self.assertEqual([(r["ok"], r["name"]) for r in rows], [(True, ".env"), (False, "ACI (APIC)")])
        self.assertEqual(rows[1]["detail"], "RuntimeError: no leaves")

    def test_the_check_gets_the_key_in_the_file_not_a_stale_one(self):
        """The web page loads .env when it starts, while the key is still CHANGE-ME, and the
        steps then save the real key into the file. The check must see the file's value."""
        self.write_env(ND_URL="https://x", ND_USER="admin", ND_API_KEY=ND_KEY)
        done = subprocess.CompletedProcess([], 0, stdout="  PASS  Nexus Dash.  ok\n", stderr="")
        with mock.patch.dict(os.environ, {"ND_API_KEY": "CHANGE-ME", "ND_USER": "someone-else"}), \
                mock.patch.object(subprocess, "run", return_value=done) as run:
            core.run_check("nd")
        env = run.call_args.kwargs["env"]
        self.assertEqual((env["ND_API_KEY"], env["ND_USER"]), (ND_KEY, "admin"))
        self.assertEqual(env["PYTHONIOENCODING"], "utf-8")

    def test_a_real_check_script_sees_the_saved_key_over_the_stale_one(self):
        """End to end with the real scripts/check_lab.py: a fake Nexus Dashboard accepts only the saved key."""
        seen = []

        class FakeNd(BaseHTTPRequestHandler):
            def do_POST(self):
                seen.append(self.headers.get("X-Nd-Apikey"))
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                self.send_response(200 if self.headers.get("X-Nd-Apikey") == ND_KEY else 401)
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), FakeNd)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        # check_lab.py reads the .env in the repo folder, so point it at the temp folder's file
        scripts = self.tmp / "scripts"
        scripts.mkdir()
        shutil.copy(ROOT / "scripts" / "check_lab.py", scripts / "check_lab.py")
        self.write_env(ND_URL=f"http://127.0.0.1:{server.server_port}", ND_USER="admin", ND_API_KEY=ND_KEY)
        with mock.patch.dict(os.environ, {"ND_API_KEY": "CHANGE-ME"}), mock.patch.object(core, "ROOT", self.tmp):
            row = core.run_check("nd", timeout=60)[0]
        self.assertTrue(seen, f"the check never reached the fake ND: {row}")
        self.assertEqual(set(seen), {ND_KEY}, "the check sent a stale key instead of the saved one")


class NextStep(SetupCase):
    def pick(self, **states):
        steps = core.steps()
        statuses = [core.Status(states.get(s.id, core.PENDING)) for s in steps]
        return lab_start.default_choice(steps, statuses)

    def test_starts_with_the_aci_password(self):
        self.assertEqual(self.pick(), "1")

    def test_while_the_fabric_builds_it_moves_on_to_the_other_steps(self):
        self.assertEqual(self.pick(aci_password=core.DONE, bootstrap=core.RUNNING), "3")
        self.assertEqual(self.pick(aci_password=core.DONE, bootstrap=core.RUNNING, credentials=core.DONE), "4")

    def test_then_it_waits_for_the_fabric(self):
        self.assertEqual(self.pick(aci_password=core.DONE, bootstrap=core.RUNNING,
                                   credentials=core.DONE, nd_key=core.DONE), "r")

    def test_then_the_lab_check_and_finally_quit(self):
        done = dict(aci_password=core.DONE, bootstrap=core.DONE, credentials=core.DONE, nd_key=core.DONE)
        self.assertEqual(self.pick(**done), "5")
        self.assertEqual(self.pick(**done, lab_check=core.DONE), "q")

    def test_a_failed_bootstrap_is_offered_after_the_other_steps(self):
        self.assertEqual(self.pick(aci_password=core.DONE, bootstrap=core.FAILED), "3")
        self.assertEqual(self.pick(aci_password=core.DONE, bootstrap=core.FAILED,
                                   credentials=core.DONE, nd_key=core.DONE), "2")

    def test_the_screen_draws_without_showing_a_value(self):
        self.write_env(APIC_URL="https://x", APIC_USER="admin", APIC_PASSWORD="secret-pw-777",
                       ND_API_KEY=ND_KEY, LLM_APP_KEY=APP_KEY)
        steps = core.steps()
        statuses = [s.status() for s in steps]
        buf = io.StringIO()
        with mock.patch.object(lab_start, "clear_screen"), \
                mock.patch.object(lab_start, "console", lab_start.Console(file=buf, width=100)):
            lab_start.draw(steps, statuses, "1")
        for secret in ("secret-pw-777", ND_KEY, APP_KEY):
            self.assertNotIn(secret, buf.getvalue())
        self.assertIn("Add the ACI password", buf.getvalue())


if __name__ == "__main__":
    unittest.main(verbosity=1)
