"""
core.py - the agent loop as an event stream. Both front ends use it:

    agent/main.py   the terminal chat (prints each event)
    ui/app          the web chat (sends each event to the browser)

The loop itself is unchanged from the lab's first version:
  1. Start each MCP server and ask it for its tools   (MCP: list_tools)
  2. Send the question + tool list to the model
  3. If the model asks for a tool, run it on the right server  (MCP: call_tool)
     - tools not marked read-only need a human to approve first
  4. Send the result back to the model, repeat until it answers in plain text
Every tool call is written to logs/audit.jsonl.

What changed is how the loop reports progress. Instead of printing, Agent.stream() is an
async generator that yields small dict events:

    {"type": "tool_call",       "id", "server", "tool", "args", "kind", "needs_approval"}
    {"type": "approval_needed", "id", "server", "tool", "args"}      (write tools only)
    {"type": "tool_result",     "id", "server", "tool", "status", "ms", "text"}
                                 status is "ok", "error" or "denied"
    {"type": "answer",          "content"}
    {"type": "error",           "message"}
    {"type": "limit",           "steps"}

A write tool waits for the `approver` the Agent was given: an async function that takes the
approval_needed event and returns True or False. No approver means every write is denied.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import sys
import time
from contextlib import AsyncExitStack
from pathlib import Path
from typing import AsyncIterator, Awaitable, Callable

import httpx
from dotenv import load_dotenv
from mcp import ClientSession, StdioServerParameters
from mcp.client.sse import sse_client
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamablehttp_client

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))
from llm import LLM  # noqa: E402
from llm_auth import register_env_secrets, scrub  # noqa: E402

load_dotenv(ROOT / ".env")
register_env_secrets()   # the model's credentials are hidden from everything printed or logged below

AUDIT_LOG = ROOT / "logs" / "audit.jsonl"
MAX_STEPS = int(os.getenv("AGENT_MAX_STEPS", "12"))
AUTO_APPROVE = os.getenv("AGENT_AUTO_APPROVE", "false").lower() == "true"
RESULT_LIMIT = 20000     # characters of one tool result passed on for display

SYSTEM_PROMPT = """You are a data center operations assistant for a lab with three domains:
Cisco Intersight (UCS servers, read-only), Cisco ACI (APIC), and Cisco Nexus Dashboard.
Use the tools to get real data; never invent device names, scores, or faults.
Before any change, state exactly what you will create or delete.
When a question spans domains, gather data from each, then connect the dots.
Nexus Dashboard tools take time ranges; call time_now first to resolve phrases like 'last hour'.
To make a report: call report_collect, write the narrative from its digest only, then call
report_build with that snapshot_id. Never put a number in the narrative that isn't in the digest;
the exact tables are added by the report server. Finish by giving the user the file paths.
To refresh an existing dashboard, call report_refresh. It re-collects the data and keeps the old
text. Report what changed, and if the numbers moved, offer to rewrite the text with report_build.
Keep answers short and use tables where they help."""

Approver = Callable[[dict], Awaitable[bool]]


def audit(entry: dict):
    AUDIT_LOG.parent.mkdir(exist_ok=True)
    entry["ts"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    with AUDIT_LOG.open("a", encoding="utf-8") as f:
        f.write(scrub(json.dumps(entry)) + "\n")   # a known secret can't end up in the log


def read_audit(limit: int = 200) -> list[dict]:
    """The newest audit entries, newest first. Lines that are not JSON are skipped."""
    if not AUDIT_LOG.exists():
        return []
    rows = []
    for line in AUDIT_LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]:
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows[::-1]


# Servers listed with "read_only": true in servers.json (e.g. Nexus Dashboard's
# built-in MCP server, which Cisco documents as GET-only) count as read-only
# even if their tools don't carry the readOnlyHint annotation.
READ_ONLY_SERVERS: set[str] = set()

# Servers listed with "approval": false only write local files (the report
# server writes to reports/), so their tools never prompt.
LOCAL_ONLY_SERVERS: set[str] = set()


def child_env() -> dict:
    """Environment for the MCP servers we start. They talk to Intersight, ACI and
    the report files, never to the AI model, so the model's credentials
    (LLM_*) aren't handed to them."""
    return {k: v for k, v in os.environ.items() if not k.startswith("LLM_")}


def is_read_only(tool, server: str = "") -> bool:
    if server in READ_ONLY_SERVERS:
        return True
    ann = getattr(tool, "annotations", None)
    return bool(ann and getattr(ann, "readOnlyHint", False))


def refresh_env() -> None:
    """Re-read .env. A long-running front end (the web page) calls this before it connects,
    because the setup steps change .env while it runs."""
    load_dotenv(ROOT / ".env", override=True)
    register_env_secrets()


class Agent:
    def __init__(self, server_names: list[str] | None, approver: Approver | None = None):
        self.llm = None          # created on first question, so MCP can be tested without a model
        self.stack = AsyncExitStack()
        self.tools = {}          # tool name -> (server name, session, mcp tool)
        self.server_names = server_names
        self.approver = approver
        self.messages = [{"role": "system", "content": SYSTEM_PROMPT}]

    async def _open(self, spec: dict):
        """Open one MCP connection. Two kinds, set in agent/servers.json:
           local  - {"command", "args"}: we start the server; MCP runs over stdio
           remote - {"url", "headers"}: the server already runs (e.g. on Nexus
                    Dashboard); MCP runs over HTTPS"""
        if "url" in spec:
            verify = str(spec.get("verify_tls", "true")).lower() == "true"

            def client_factory(headers=None, timeout=None, auth=None):
                return httpx.AsyncClient(headers=headers, timeout=timeout, auth=auth,
                                         verify=verify, follow_redirects=True)

            opener = sse_client if spec.get("transport") == "sse" else streamablehttp_client
            streams = await self.stack.enter_async_context(
                opener(spec["url"], headers=spec.get("headers"), httpx_client_factory=client_factory))
            return streams[0], streams[1]
        cmd = sys.executable if spec["command"] == "python" else shutil.which(spec["command"])
        params = StdioServerParameters(command=cmd, args=[str(ROOT / a) for a in spec["args"]],
                                       env=child_env(), cwd=str(ROOT))
        return await self.stack.enter_async_context(stdio_client(params))

    async def connect(self) -> list[dict]:
        """Start the MCP servers. Returns one row per server:
        {"server", "ok", "tools", "error"}. A server that is down does not stop the others."""
        # ${VAR} in servers.json is filled in from .env, so no secrets live in the file
        raw = (ROOT / "agent" / "servers.json").read_text()
        config = json.loads(re.sub(r"\$\{(\w+)\}", lambda m: os.getenv(m.group(1), ""), raw))
        rows = []
        for name, spec in config.items():
            if self.server_names and name not in self.server_names:
                continue
            try:
                read, write = await self._open(spec)
                session = await self.stack.enter_async_context(ClientSession(read, write))
                await session.initialize()
                listing = await session.list_tools()
            except Exception as e:  # keep going if one domain is down
                rows.append({"server": name, "ok": False, "tools": 0, "error": scrub(e)})
                continue
            for t in listing.tools:
                self.tools[t.name] = (name, session, t)
            if str(spec.get("read_only", "")).lower() == "true":
                READ_ONLY_SERVERS.add(name)
            if str(spec.get("approval", "")).lower() == "false":
                LOCAL_ONLY_SERVERS.add(name)
            rows.append({"server": name, "ok": True, "tools": len(listing.tools), "error": ""})
        return rows

    def tool_specs(self) -> list[dict]:
        return [{"name": t.name, "description": t.description or "",
                 "parameters": t.inputSchema or {"type": "object", "properties": {}}}
                for _, _, t in self.tools.values()]

    def kind(self, name: str) -> str:
        """'read', 'local' (writes only local files) or 'write' (changes a system)."""
        server, _, tool = self.tools[name]
        if is_read_only(tool, server):
            return "read"
        return "local" if server in LOCAL_ONLY_SERVERS else "write"

    def tool_infos(self) -> list[dict]:
        return [{"name": n, "server": s, "kind": self.kind(n),
                 "description": (t.description or "").splitlines()[0] if t.description else ""}
                for n, (s, _, t) in sorted(self.tools.items())]

    def reset(self) -> None:
        self.messages = self.messages[:1]

    async def _run_tool(self, call: dict) -> AsyncIterator[dict]:
        """Run one tool call. Yields events, then a tool_result carrying "_output",
        the text that goes back to the model."""
        name, args = call["name"], call["args"]
        if name not in self.tools:
            msg = json.dumps({"error": f"unknown tool {name}"})
            yield {"type": "tool_result", "id": call["id"], "server": "", "tool": name,
                   "status": "error", "ms": 0, "text": msg, "_output": msg}
            return
        server, session, tool = self.tools[name]
        kind = self.kind(name)
        needs_approval = kind == "write" and not AUTO_APPROVE
        info = {"id": call["id"], "server": server, "tool": name, "args": args}
        yield {"type": "tool_call", **info, "kind": kind, "needs_approval": needs_approval}

        if needs_approval:
            yield {"type": "approval_needed", **info}
            approved = bool(self.approver and await self.approver({"type": "approval_needed", **info}))
            if not approved:
                audit({"server": server, "tool": name, "args": args, "status": "denied"})
                msg = json.dumps({"error": "The user denied this action. Do not retry it."})
                yield {"type": "tool_result", **info, "status": "denied", "ms": 0,
                       "text": msg, "_output": msg}
                return

        t0 = time.time()
        try:
            result = await session.call_tool(name, args)
            text = "\n".join(c.text for c in result.content if getattr(c, "type", "") == "text")
            status = "error" if result.isError else "ok"
        except Exception as e:
            text, status = json.dumps({"error": str(e)}), "error"
        ms = int((time.time() - t0) * 1000)
        audit({"server": server, "tool": name, "args": args, "status": status, "ms": ms,
               "result_chars": len(text)})
        shown = scrub(text)
        if len(shown) > RESULT_LIMIT:
            shown = shown[:RESULT_LIMIT] + f"\n... ({len(text) - RESULT_LIMIT} more characters not shown)"
        yield {"type": "tool_result", **info, "status": status, "ms": ms, "text": shown, "_output": text}

    async def stream(self, question: str) -> AsyncIterator[dict]:
        """Ask one question. Yields the events described at the top of this file."""
        self.messages.append({"role": "user", "content": question})
        for _ in range(MAX_STEPS):
            try:
                if self.llm is None:
                    self.llm = LLM()
                reply = await asyncio.to_thread(self.llm.chat, self.messages, self.tool_specs())
            except Exception as e:
                yield {"type": "error", "message": scrub(e)}
                return
            self.messages.append(reply["raw_message"])
            if not reply["tool_calls"]:
                yield {"type": "answer", "content": scrub(reply["content"])}
                return
            for call in reply["tool_calls"]:
                output = ""
                async for event in self._run_tool(call):
                    if event["type"] == "tool_result":
                        output = event.pop("_output")
                    yield event
                self.messages.append({"role": "tool", "tool_call_id": call["id"],
                                      "name": call["name"], "content": output})
        yield {"type": "limit", "steps": MAX_STEPS}
