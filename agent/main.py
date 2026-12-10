"""
main.py - the lab's AI agent in the terminal. Run from the repo root:

    python agent/main.py                       # all servers in agent/servers.json
    python agent/main.py --servers intersight  # just one (used in Lab 01)

The agent loop is in agent/core.py, written as a stream of events:
  1. Start each MCP server and ask it for its tools   (MCP: list_tools)
  2. Send the question + tool list to the model
  3. If the model asks for a tool, run it on the right server  (MCP: call_tool)
     - tools not marked read-only need a human "y" first
  4. Send the result back to the model, repeat until it answers in plain text
This file only prints those events. The web page (./lab.sh ui) shows the same events.
Every tool call is written to logs/audit.jsonl.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))
import core  # noqa: E402
from core import (AUDIT_LOG, AUTO_APPROVE, LOCAL_ONLY_SERVERS, MAX_STEPS, READ_ONLY_SERVERS,  # noqa: E402,F401
                  SYSTEM_PROMPT, audit, child_env, is_read_only)
from llm_auth import scrub  # noqa: E402

SHOW_RESULTS = os.getenv("AGENT_SHOW_RESULTS", "true").lower() == "true"

# ANSI colors (work in the VS Code terminal and Windows Terminal)
C = {"dim": "\033[2m", "cyan": "\033[36m", "yellow": "\033[33m", "green": "\033[32m",
     "red": "\033[31m", "bold": "\033[1m", "off": "\033[0m"}
if os.name == "nt":
    os.system("")  # turns on ANSI handling in older Windows consoles


async def ask_in_terminal(event: dict) -> bool:
    """The terminal's approver: a write tool runs only if the person types y."""
    answer = await asyncio.to_thread(
        input, f"{C['yellow']}  This tool CHANGES the {event['server']} environment. Approve? [y/N] {C['off']}")
    return answer.strip().lower() == "y"


class Agent(core.Agent):
    """The core agent with terminal output."""

    def __init__(self, server_names: list[str] | None):
        super().__init__(server_names, approver=ask_in_terminal)

    async def connect(self):
        rows = await super().connect()
        for r in rows:
            if r["ok"]:
                print(f"{C['green']}✓ {r['server']}{C['off']}: {r['tools']} tools")
            else:
                print(f"{C['red']}✗ {r['server']}: could not start ({r['error']}){C['off']}")
        return rows

    def print_tools(self):
        for info in self.tool_infos():
            tag = {"read": "read ", "local": "local"}.get(info["kind"], f"{C['yellow']}WRITE{C['off']}")
            print(f"  [{tag}] {C['cyan']}{info['name']}{C['off']}  {C['dim']}({info['server']}){C['off']}")
            print(f"          {C['dim']}{info['description']}{C['off']}")

    async def ask(self, question: str):
        async for ev in self.stream(question):
            kind = ev["type"]
            if kind == "tool_call":
                print(f"{C['cyan']}→ {ev['server']}.{ev['tool']}{C['off']}({json.dumps(ev['args'])})")
            elif kind == "tool_result" and ev["status"] != "denied":
                if SHOW_RESULTS:
                    flat = " ".join(ev["text"].split())     # one line, however the server formatted it
                    preview = flat if len(flat) < 300 else flat[:300] + " …"
                    print(f"{C['dim']}  ← {ev['status']} in {ev['ms']} ms: {preview}{C['off']}")
            elif kind == "answer":
                print(f"\n{C['bold']}Agent:{C['off']} {ev['content']}\n")
            elif kind == "error":
                print(f"{C['red']}Error: {ev['message']}{C['off']}")
            elif kind == "limit":
                print(f"{C['red']}Stopped after {ev['steps']} steps.{C['off']}")

    async def repl(self):
        print(f"\nAsk a question. Commands: {C['cyan']}/tools{C['off']}  "
              f"{C['cyan']}/reset{C['off']}  {C['cyan']}/quit{C['off']}\n")
        while True:
            try:
                q = (await asyncio.to_thread(input, f"{C['bold']}You:{C['off']} ")).strip()
            except (EOFError, KeyboardInterrupt):
                break
            if not q:
                continue
            if q == "/quit":
                break
            if q == "/tools":
                self.print_tools()
                continue
            if q == "/reset":
                self.reset()
                print("Conversation cleared.")
                continue
            try:
                await self.ask(q)
            except Exception as e:
                print(f"{C['red']}Error: {scrub(e)}{C['off']}")


async def main():
    p = argparse.ArgumentParser(description="AI agent for the DC MCP lab")
    p.add_argument("--servers", nargs="*", help="only start these servers (default: all)")
    p.add_argument("--ask", action="append",
                   help="ask a question and exit; repeat it to ask follow-ups in the same conversation")
    args = p.parse_args()

    agent = Agent(args.servers)
    try:
        await agent.connect()
        if not agent.tools:
            print("No MCP servers started. Check .env and run scripts/check_lab.py.")
            return
        if args.ask:
            for question in args.ask:
                if len(args.ask) > 1:        # show each prompt, so the output reads like a session
                    print(f"{C['bold']}You:{C['off']} {question}")
                await agent.ask(question)
        else:
            await agent.repl()
    finally:
        await agent.stack.aclose()


if __name__ == "__main__":
    asyncio.run(main())
