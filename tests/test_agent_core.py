"""
test_agent_core.py - offline checks of the agent event stream (agent/core.py) and the
terminal front end (agent/main.py). A fake model and a fake MCP session stand in for the
real ones, so no lab systems or accounts are needed.

    python tests/test_agent_core.py

Covers: event order, read tools running without a prompt, write tools waiting for the
approver, approve and deny, the denial text reaching the model, no approver meaning deny,
AGENT_AUTO_APPROVE, the audit log, secrets scrubbed from results, the step limit, model
errors, and the terminal renderer still printing what the old loop printed.
"""
from __future__ import annotations

import asyncio
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))

import core  # noqa: E402
import main as cli  # noqa: E402


def run(coro):
    return asyncio.run(coro)


class FakeSession:
    def __init__(self, text="ok-result", is_error=False):
        self.calls = []
        self.text, self.is_error = text, is_error

    async def call_tool(self, name, args):
        self.calls.append((name, args))
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=self.text)], isError=self.is_error)


def tool(name, read_only):
    ann = SimpleNamespace(readOnlyHint=read_only)
    return SimpleNamespace(name=name, description=f"{name} does a thing.\nSecond line.",
                           annotations=ann, inputSchema={"type": "object", "properties": {}})


class FakeLLM:
    """Plays back a list of replies and remembers the messages it was sent."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.seen = []

    def chat(self, messages, tools):
        self.seen.append([dict(m) for m in messages])
        return self.replies.pop(0)


def say(text):
    return {"content": text, "tool_calls": [], "raw_message": {"role": "assistant", "content": text}}


def call(name, args=None, cid="c1"):
    return {"content": "", "tool_calls": [{"id": cid, "name": name, "args": args or {}}],
            "raw_message": {"role": "assistant", "content": "",
                            "tool_calls": [{"id": cid, "type": "function",
                                            "function": {"name": name, "arguments": json.dumps(args or {})}}]}}


class CoreCase(unittest.TestCase):
    def setUp(self):
        tmp = Path(tempfile.mkdtemp())
        patches = [mock.patch.object(core, "AUDIT_LOG", tmp / "audit.jsonl"),
                   mock.patch.object(core, "AUTO_APPROVE", False),
                   mock.patch.object(core, "READ_ONLY_SERVERS", set()),
                   mock.patch.object(core, "LOCAL_ONLY_SERVERS", set())]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.audit_log = tmp / "audit.jsonl"

    def agent(self, replies, approver=None, text="ok-result"):
        a = core.Agent(None, approver=approver)
        self.session = FakeSession(text)
        a.tools = {"get_thing": ("aci", self.session, tool("get_thing", True)),
                   "make_thing": ("aci", self.session, tool("make_thing", False)),
                   "write_file": ("report", self.session, tool("write_file", False))}
        core.LOCAL_ONLY_SERVERS.add("report")
        a.llm = FakeLLM(replies)
        return a

    def events(self, agent, question="hi"):
        async def go():
            return [e async for e in agent.stream(question)]
        return run(go())

    def audit_rows(self):
        if not self.audit_log.exists():
            return []
        return [json.loads(x) for x in self.audit_log.read_text().splitlines()]


class StreamTests(CoreCase):
    def test_plain_answer(self):
        ev = self.events(self.agent([say("hello")]))
        self.assertEqual([e["type"] for e in ev], ["answer"])
        self.assertEqual(ev[0]["content"], "hello")

    def test_read_tool_runs_without_asking(self):
        asked = []

        async def approver(e):
            asked.append(e)
            return True

        a = self.agent([call("get_thing", {"x": 1}), say("done")], approver)
        ev = self.events(a)
        self.assertEqual([e["type"] for e in ev], ["tool_call", "tool_result", "answer"])
        self.assertEqual(asked, [])
        self.assertEqual(ev[0]["kind"], "read")
        self.assertFalse(ev[0]["needs_approval"])
        self.assertEqual(self.session.calls, [("get_thing", {"x": 1})])
        self.assertEqual(ev[1]["status"], "ok")
        self.assertEqual(ev[1]["text"], "ok-result")
        self.assertNotIn("_output", ev[1])

    def test_local_only_server_never_prompts(self):
        a = self.agent([call("write_file"), say("done")])
        ev = self.events(a)
        self.assertEqual([e["type"] for e in ev], ["tool_call", "tool_result", "answer"])
        self.assertEqual(ev[0]["kind"], "local")
        self.assertEqual(len(self.session.calls), 1)

    def test_write_waits_for_approval_and_runs_when_approved(self):
        seen = []

        async def approver(e):
            seen.append(e)
            return True

        a = self.agent([call("make_thing", {"name": "t1"}), say("created")], approver)
        ev = self.events(a)
        self.assertEqual([e["type"] for e in ev], ["tool_call", "approval_needed", "tool_result", "answer"])
        self.assertEqual(ev[0]["kind"], "write")
        self.assertTrue(ev[0]["needs_approval"])
        self.assertEqual(seen[0]["args"], {"name": "t1"})
        self.assertEqual(self.session.calls, [("make_thing", {"name": "t1"})])
        self.assertEqual([r["status"] for r in self.audit_rows()], ["ok"])

    def test_denied_write_does_not_run_and_the_model_is_told(self):
        async def approver(e):
            return False

        a = self.agent([call("make_thing"), say("ok, not doing that")], approver)
        ev = self.events(a)
        self.assertEqual([e["type"] for e in ev], ["tool_call", "approval_needed", "tool_result", "answer"])
        self.assertEqual(ev[2]["status"], "denied")
        self.assertEqual(self.session.calls, [])
        tool_msg = [m for m in a.llm.seen[1] if m["role"] == "tool"][0]
        self.assertIn("denied", tool_msg["content"])
        self.assertIn("Do not retry", tool_msg["content"])
        self.assertEqual([r["status"] for r in self.audit_rows()], ["denied"])

    def test_no_approver_means_deny(self):
        a = self.agent([call("make_thing"), say("ok")], approver=None)
        ev = self.events(a)
        self.assertEqual(ev[2]["status"], "denied")
        self.assertEqual(self.session.calls, [])

    def test_the_stream_pauses_until_the_approver_answers(self):
        """The approval_needed event is delivered first; the tool runs only after the answer."""
        gate = {}

        async def go():
            loop = asyncio.get_running_loop()
            gate["future"] = loop.create_future()

            async def approver(e):
                return await gate["future"]

            a = self.agent([call("make_thing"), say("done")], approver)
            got = []
            task_events = a.stream("go")
            got.append(await task_events.__anext__())          # tool_call
            got.append(await task_events.__anext__())          # approval_needed
            self.assertEqual(got[-1]["type"], "approval_needed")
            self.assertEqual(self.session.calls, [])            # nothing ran yet
            nxt = asyncio.ensure_future(task_events.__anext__())
            await asyncio.sleep(0.05)
            self.assertFalse(nxt.done())                        # still waiting for the human
            gate["future"].set_result(True)
            got.append(await nxt)                               # tool_result
            self.assertEqual(got[-1]["status"], "ok")
            self.assertEqual(len(self.session.calls), 1)

        run(go())

    def test_auto_approve_skips_the_prompt(self):
        with mock.patch.object(core, "AUTO_APPROVE", True):
            a = self.agent([call("make_thing"), say("done")])
            ev = self.events(a)
        self.assertEqual([e["type"] for e in ev], ["tool_call", "tool_result", "answer"])
        self.assertFalse(ev[0]["needs_approval"])

    def test_tool_errors_are_reported_and_audited(self):
        a = self.agent([call("get_thing"), say("it failed")])
        a.tools["get_thing"][1].is_error = True
        ev = self.events(a)
        self.assertEqual(ev[1]["status"], "error")
        self.assertEqual(self.audit_rows()[0]["status"], "error")

    def test_unknown_tool_is_an_error_result(self):
        ev = self.events(self.agent([call("nope"), say("ok")]))
        self.assertEqual(ev[0]["type"], "tool_result")
        self.assertEqual(ev[0]["status"], "error")

    def test_secrets_are_scrubbed_from_results_the_user_sees(self):
        from llm_auth import register_secret
        register_secret("very-secret-value-123")
        a = self.agent([call("get_thing"), say("ok")], text="token=very-secret-value-123 done")
        ev = self.events(a)
        self.assertNotIn("very-secret-value-123", ev[1]["text"])
        self.assertIn("***", ev[1]["text"])

    def test_step_limit(self):
        with mock.patch.object(core, "MAX_STEPS", 2):
            a = self.agent([call("get_thing", cid="a"), call("get_thing", cid="b"), say("never")])
            ev = self.events(a)
        self.assertEqual(ev[-1], {"type": "limit", "steps": 2})

    def test_model_failure_is_an_error_event(self):
        a = self.agent([])
        a.llm.chat = mock.Mock(side_effect=RuntimeError("LLM HTTP 500"))
        ev = self.events(a)
        self.assertEqual(ev, [{"type": "error", "message": "LLM HTTP 500"}])

    def test_reset_keeps_only_the_system_prompt(self):
        a = self.agent([say("hello")])
        self.events(a)
        self.assertGreater(len(a.messages), 1)
        a.reset()
        self.assertEqual(len(a.messages), 1)
        self.assertEqual(a.messages[0]["role"], "system")

    def test_tool_infos(self):
        infos = {i["name"]: i for i in self.agent([]).tool_infos()}
        self.assertEqual(infos["get_thing"]["kind"], "read")
        self.assertEqual(infos["make_thing"]["kind"], "write")
        self.assertEqual(infos["write_file"]["kind"], "local")
        self.assertEqual(infos["get_thing"]["description"], "get_thing does a thing.")

    def test_read_audit_newest_first(self):
        core.audit({"tool": "first"})
        core.audit({"tool": "second"})
        self.assertEqual([r["tool"] for r in core.read_audit()], ["second", "first"])


class TerminalTests(CoreCase):
    def terminal_agent(self, replies, typed):
        a = cli.Agent(None)
        base = self.agent(replies)
        a.tools, a.llm = base.tools, base.llm
        return a

    def output_of(self, agent, question, typed=()):
        """What the terminal shows, including the text of every prompt input() was given."""
        buf = io.StringIO()
        with mock.patch("builtins.input", side_effect=list(typed)) as fake_input, \
                contextlib.redirect_stdout(buf):
            run(agent.ask(question))
        prompts = "".join(c.args[0] for c in fake_input.call_args_list if c.args)
        return prompts + buf.getvalue()

    def test_read_tool_prints_arrow_and_result_then_the_answer(self):
        a = self.terminal_agent([call("get_thing", {"x": 1}), say("all good")], [])
        out = self.output_of(a, "q")
        self.assertIn("→ aci.get_thing", out)
        self.assertIn('{"x": 1}', out)
        self.assertIn("← ok in", out)
        self.assertIn("Agent:", out)
        self.assertIn("all good", out)

    def test_write_prompts_and_y_approves(self):
        a = self.terminal_agent([call("make_thing"), say("done")], [])
        out = self.output_of(a, "q", typed=["y"])
        self.assertIn("CHANGES the aci environment", out)
        self.assertEqual(len(self.session.calls), 1)

    def test_write_prompts_and_anything_else_denies(self):
        a = self.terminal_agent([call("make_thing"), say("ok")], [])
        out = self.output_of(a, "q", typed=[""])
        self.assertIn("CHANGES the aci environment", out)
        self.assertEqual(self.session.calls, [])
        self.assertNotIn("← ", out)

    def test_model_error_prints_error_line(self):
        a = self.terminal_agent([], [])
        a.llm.chat = mock.Mock(side_effect=RuntimeError("boom"))
        out = self.output_of(a, "q")
        self.assertIn("Error: boom", out)


if __name__ == "__main__":
    unittest.main(verbosity=1)
