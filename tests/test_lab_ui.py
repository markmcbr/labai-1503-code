"""
test_lab_ui.py - offline checks of the setup web page (scripts/lab_ui.py).

    python tests/test_lab_ui.py

Starts the page's server on a free local port with a temporary folder behind it. Covers: the
token and Host checks, what the page may change (two settings only), that no value is ever
sent back, that a step can't be started twice, and that Run reports its result.
"""
from __future__ import annotations

import json
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import lab_setup_core as core  # noqa: E402
import lab_ui  # noqa: E402
import test_lab_setup as base  # noqa: E402

SECRET = "secret-pw-777"


class UiCase(base.SetupCase):
    def setUp(self):
        super().setUp()
        lab_ui._running.clear()
        lab_ui._last.clear()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), lab_ui.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.write_env(APIC_URL="https://x", APIC_USER="admin", APIC_PASSWORD="CHANGE-ME", ND_API_KEY="CHANGE-ME")

    def call(self, path, body=None, token=lab_ui.TOKEN, host=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method="GET" if body is None else "POST")
        if token:
            req.add_header("X-Lab-Token", token)
        if host:
            req.add_header("Host", host)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()


class Guards(UiCase):
    def test_page_carries_the_token(self):
        code, html = self.call("/")
        self.assertEqual(code, 200)
        self.assertIn(lab_ui.TOKEN, html)
        self.assertNotIn("__TOKEN__", html)

    def test_changes_need_the_token(self):
        for token in (None, "wrong"):
            code, _ = self.call("/api/env", {"key": "APIC_PASSWORD", "value": SECRET}, token=token)
            self.assertEqual(code, 403)
        self.assertNotIn(SECRET, (self.tmp / ".env").read_text())

    def test_another_host_name_is_refused(self):
        self.assertEqual(self.call("/api/steps", host="evil.example.com")[0], 403)
        self.assertEqual(self.call("/api/steps", host=f"localhost:{self.server.server_port}")[0], 200)

    def test_unknown_paths_are_404(self):
        self.assertEqual(self.call("/nope")[0], 404)
        self.assertEqual(self.call("/api/steps/nope/run", {})[0], 404)


class Settings(UiCase):
    def test_saves_the_two_manual_settings_without_echoing_them(self):
        code, text = self.call("/api/env", {"key": "APIC_PASSWORD", "value": SECRET})
        self.assertEqual(code, 200)
        self.assertNotIn(SECRET, text)
        self.assertEqual(json.loads(text)["characters"], len(SECRET))
        self.assertEqual(core.values()["APIC_PASSWORD"], SECRET)

    def test_other_settings_are_refused(self):
        for key in ("LLM_APP_KEY", "APIC_URL", "INTERSIGHT_KEY_ID", ""):
            code, _ = self.call("/api/env", {"key": key, "value": "x"})
            self.assertEqual(code, 400, key)

    def test_empty_and_multi_line_values_are_refused(self):
        for value in ("", "   ", "a\nb"):
            self.assertEqual(self.call("/api/env", {"key": "ND_API_KEY", "value": value})[0], 400)

    def test_steps_never_hold_a_value(self):
        self.call("/api/env", {"key": "APIC_PASSWORD", "value": SECRET})
        code, text = self.call("/api/steps")
        self.assertEqual(code, 200)
        self.assertNotIn(SECRET, text)
        steps = json.loads(text)
        self.assertEqual([s["id"] for s in steps], ["aci_password", "bootstrap", "credentials", "nd_key", "lab_check"])
        self.assertEqual([s["env_key"] for s in steps], ["APIC_PASSWORD", "", "", "ND_API_KEY", ""])


class Running(UiCase):
    def wait_idle(self, step_id):
        for _ in range(100):
            if not lab_ui._running[step_id].is_alive():
                return
            time.sleep(0.05)
        self.fail("the step never finished")

    def test_run_reports_its_result(self):
        row = {"ok": True, "name": "Nexus Dash.", "detail": "built-in MCP server answered with 10 tools"}
        self.write_env(ND_URL="https://x", ND_USER="admin", ND_API_KEY="test-key")
        with mock.patch.object(core, "run_check", return_value=[row]):
            self.assertEqual(self.call("/api/steps/nd_key/run", {})[0], 202)
            self.wait_idle("nd_key")
        nd = next(s for s in json.loads(self.call("/api/steps")[1]) if s["id"] == "nd_key")
        self.assertEqual(nd["state"], "done")
        self.assertIn("answered with 10 tools", nd["message"]["detail"])

    def test_a_step_that_is_running_is_not_started_twice(self):
        gate = threading.Event()
        self.write_env(ND_URL="https://x", ND_USER="admin", ND_API_KEY="test-key")
        slow = lambda only="", timeout=300: (gate.wait(5) and [{"ok": True, "name": "n", "detail": "ok"}])  # noqa: E731
        with mock.patch.object(core, "run_check", side_effect=slow):
            self.assertEqual(self.call("/api/steps/nd_key/run", {})[0], 202)
            code, _ = self.call("/api/steps/nd_key/run", {})
            nd = next(s for s in json.loads(self.call("/api/steps")[1]) if s["id"] == "nd_key")
            gate.set()
            self.wait_idle("nd_key")
        self.assertEqual(code, 409)
        self.assertEqual(nd["state"], "running")

    def test_an_error_in_a_step_is_shown_not_raised(self):
        self.write_env(ND_URL="https://x", ND_USER="admin", ND_API_KEY="test-key")
        with mock.patch.object(core, "run_check", side_effect=RuntimeError("boom")):
            self.call("/api/steps/nd_key/run", {})
            self.wait_idle("nd_key")
        nd = next(s for s in json.loads(self.call("/api/steps")[1]) if s["id"] == "nd_key")
        self.assertIn("boom", nd["message"]["detail"])


class Launcher(unittest.TestCase):
    def test_a_broken_container_runtime_falls_back_to_python(self):
        broken = mock.Mock(returncode=125)
        with mock.patch.object(lab_ui, "container_cli", return_value="/usr/bin/podman"), \
                mock.patch.object(lab_ui.subprocess, "run", return_value=broken), \
                mock.patch.object(lab_ui.subprocess, "call", side_effect=AssertionError("ran a container")), \
                mock.patch.object(lab_ui, "serve") as serve:
            self.assertEqual(lab_ui.launch(port=18099, open_browser=False), 0)
        serve.assert_called_once()

    def test_no_container_flag_skips_the_runtime(self):
        with mock.patch.object(lab_ui, "container_cli", return_value="/usr/bin/podman"), \
                mock.patch.object(lab_ui.subprocess, "run", side_effect=AssertionError("asked the runtime")), \
                mock.patch.object(lab_ui, "serve") as serve:
            lab_ui.launch(port=18099, no_container=True, open_browser=False)
        serve.assert_called_once()


if __name__ == "__main__":
    unittest.main(verbosity=1)
