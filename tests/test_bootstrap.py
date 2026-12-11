"""
test_bootstrap.py - offline checks of the ACI fabric bootstrap (scripts/bootstrap_aci_fabric.py)
and of the membership list it reads (mcp_servers/aci_server.py, _membership).

    python tests/test_bootstrap.py

The APIC is a scripted fake: each check of the fabric returns the next prepared answer
(the last one repeats). Covers:
  - a switch listed twice, or a non-switch entry (role 'vip'), is not registered twice,
    not counted as waiting, and does not keep the bootstrap from finishing
  - --expect stops as soon as that many are active, but not while a switch is still waiting
  - the membership list shows each switch once and leaves out the 'vip' entries
"""
from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
for p in (ROOT / "scripts", ROOT / "mcp_servers"):
    sys.path.insert(0, str(p))

import bootstrap_aci_fabric as bootstrap  # noqa: E402

VIP = "uni/fabric/ipv6protp-default/ipv6expg-default"


def waiting(serial, role="spine"):
    return {"serial": serial, "role": role, "model": "N9K", "pod": "1", "state": "discovering"}


def joined(serial, node_id, name, state="active", role="spine"):
    return {"node_id": str(node_id), "name": name, "serial": serial, "role": role, "pod": "1", "state": state}


def check(pending=(), registered=()):
    return {"pending": list(pending), "registered": list(registered), "controllers": []}


class FakeApic:
    def __init__(self, answers):
        self.answers, self.calls, self.registered = list(answers), 0, []
        self.module = types.SimpleNamespace(URL="https://apic.test", _membership=self._membership,
                                            aci_register_node=self._register)

    def _membership(self):
        answer = self.answers[min(self.calls, len(self.answers) - 1)]
        self.calls += 1
        return answer

    def _register(self, serial, node_id, name, role, pod):
        self.registered.append((serial, node_id, name, role))
        return {}


class Bootstrap(unittest.TestCase):
    def run_bootstrap(self, answers, *argv):
        apic = FakeApic(answers)
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(sys.modules, {"aci_server": apic.module}), \
                mock.patch.object(bootstrap, "STATUS_FILE", Path(tmp) / "status.json"), \
                mock.patch.object(bootstrap.time, "sleep"), \
                mock.patch.object(sys, "argv", ["bootstrap", "--poll", "0", "--timeout", "3", *argv]), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            bootstrap.main()
            status = json.loads((Path(tmp) / "status.json").read_text())
        return apic, out.getvalue(), status

    def test_a_switch_listed_twice_and_a_non_switch_are_not_registered_or_counted(self):
        apic, out, status = self.run_bootstrap([
            check(pending=[waiting("A"), waiting("A"), waiting("B"), waiting("B"), waiting(VIP, "vip")]),
            check(registered=[joined("A", 201, "spine-201"), joined("B", 202, "spine-202")]),
        ], "--expect", "2")
        self.assertEqual([r[0] for r in apic.registered], ["A", "B"])        # one try each
        self.assertNotIn("!", out)                                           # no 'already registered' errors
        self.assertIn("pending: 2", out)                                     # the two switches, not five rows
        self.assertEqual(out.count(f"? {VIP}"), 1)                           # the non-switch is mentioned once
        self.assertEqual((status["state"], status["active"]), ("done", 2))

    def test_expect_does_not_stop_while_a_switch_is_still_waiting(self):
        both = [joined("A", 201, "spine-201"), joined("B", 202, "spine-202")]
        apic, out, status = self.run_bootstrap([
            check(pending=[waiting("C", "leaf")], registered=both),
            check(registered=both + [joined("C", 101, "leaf-101", role="leaf")]),
        ], "--expect", "2")
        self.assertEqual([r[0] for r in apic.registered], ["C"])
        self.assertEqual(apic.calls, 3)            # the first check, the second, and the final listing
        self.assertEqual(status["active"], 3)

    def test_expect_stops_at_once_when_that_many_are_active_and_nothing_waits(self):
        apic, _, status = self.run_bootstrap([
            check(registered=[joined("A", 201, "spine-201"), joined("B", 202, "spine-202")]),
        ], "--expect", "2")
        self.assertEqual(apic.calls, 2)            # one check and the final listing
        self.assertEqual(status["state"], "done")

    def test_a_non_switch_entry_does_not_keep_the_bootstrap_waiting(self):
        """Without --expect it waits for a quiet period. A 'vip' entry used to reset that every time."""
        apic, _, status = self.run_bootstrap([
            check(pending=[waiting(VIP, "vip")], registered=[joined("A", 201, "spine-201")]),
        ], "--settle", "2")
        self.assertEqual(apic.calls, 3)            # two quiet checks and the final listing
        self.assertEqual(status["state"], "done")


class MembershipList(unittest.TestCase):
    def test_each_switch_is_listed_once_and_vip_entries_are_left_out(self):
        import aci_server

        def row(serial, role):
            return {"dhcpClient": {"attributes": {"id": serial, "nodeRole": role, "nodeId": "0",
                                                  "model": "N9K-C9508", "podId": "1"}}}

        def fake_req(method, path, **kw):
            if "dhcpClient" in path:
                return [row("TEP-1-103", "spine"), row("TEP-1-103", "spine"), row("TEP-1-104", "spine"),
                        row("TEP-1-104", "spine"), row(VIP, "vip")]
            return []

        with mock.patch.object(aci_server, "_req", side_effect=fake_req):
            pending = aci_server._membership()["pending"]
        self.assertEqual([p["serial"] for p in pending], ["TEP-1-103", "TEP-1-104"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
