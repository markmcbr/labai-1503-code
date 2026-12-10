"""
agent_session.py - the one agent conversation behind the web page.

Each lab VM has one attendee, so there is one session: the MCP servers are started once,
and the conversation survives a page reload. The web page (any number of browser tabs)
only sends questions and approve / deny answers; everything else happens here.

Approvals are enforced here, not in the browser. A write tool waits on a future that only
exists while the agent is actually asking about that call, and only an authenticated
socket's "approve" message can resolve it. No answer within the timeout counts as a deny.
"""
from __future__ import annotations

import asyncio
from typing import Callable

from llm_auth import scrub

TRANSCRIPT_LIMIT = 1000        # events kept so a reloaded page can redraw the conversation
MAX_QUESTION = 4000            # characters


class AgentSession:
    def __init__(self, agent_factory: Callable, approval_timeout: float = 300.0):
        """agent_factory(approver) returns a core.Agent that is not connected yet."""
        self.factory = agent_factory
        self.approval_timeout = approval_timeout
        self.agent = None
        self.servers: list[dict] = []
        self.ready = False
        self.start_error = ""
        self.clients: set = set()
        self.transcript: list[dict] = []
        self.pending: dict[str, asyncio.Future] = {}
        self.busy = False
        self._ask_task: asyncio.Task | None = None
        self._runner: asyncio.Task | None = None
        self._stop_runner: asyncio.Event | None = None

    # ---- the MCP connections live in one long-running task ---------------
    # (they use task groups, which must be closed by the task that opened them)

    def start(self) -> None:
        if self._runner and not self._runner.done():
            return
        self.ready, self.start_error, self.servers, self.agent = False, "", [], None
        self._stop_runner = asyncio.Event()
        self._runner = asyncio.create_task(self._run_agent())

    async def _run_agent(self) -> None:
        agent = None
        try:
            agent = self.factory(self._approve)
            self.servers = await agent.connect()
            if not agent.tools:
                self.start_error = ("No tool servers started. Check the Setup tab, then press Restart tools.")
            self.agent, self.ready = agent, bool(agent.tools)
            await self.broadcast(self.hello("ready"))
            await self._stop_runner.wait()
        except asyncio.CancelledError:
            pass
        except Exception as e:                       # shown on the page, with secrets removed
            self.start_error = f"Could not start the tool servers: {scrub(e)}"
            await self.broadcast(self.hello("ready"))
        finally:
            self.ready = False
            if agent is not None:
                try:
                    await agent.stack.aclose()
                except Exception:
                    pass

    async def restart(self) -> None:
        """Stop everything and start the tool servers again (picks up a changed .env)."""
        await self.stop()
        await self._stop_runner_task()
        self.transcript.clear()
        self.start()
        await self.broadcast({"type": "reset"})
        await self.broadcast(self.hello("starting"))

    async def _stop_runner_task(self) -> None:
        if self._runner and not self._runner.done():
            self._stop_runner.set()
            try:
                await asyncio.wait_for(self._runner, 15)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                self._runner.cancel()

    async def shutdown(self) -> None:
        await self.stop()
        await self._stop_runner_task()

    # ---- talking to the browsers ------------------------------------------

    def hello(self, kind: str = "hello") -> dict:
        return {"type": kind, "ready": self.ready, "error": self.start_error, "servers": self.servers,
                "tools": self.agent.tool_infos() if self.agent and self.ready else [],
                "busy": self.busy, "pending": list(self.pending)}

    async def attach(self, ws) -> None:
        self.clients.add(ws)
        self.start()
        await ws.send_json({**self.hello("hello"), "transcript": self.transcript})

    def detach(self, ws) -> None:
        self.clients.discard(ws)

    async def broadcast(self, event: dict) -> None:
        for ws in list(self.clients):
            try:
                await ws.send_json(event)
            except Exception:
                self.clients.discard(ws)

    async def emit(self, event: dict) -> None:
        """Keep the event for page reloads, and send it to every open page."""
        self.transcript.append(event)
        del self.transcript[:-TRANSCRIPT_LIMIT]
        await self.broadcast(event)

    # ---- messages from the page --------------------------------------------

    async def handle(self, ws, msg: dict) -> None:
        kind = msg.get("type")
        if kind == "ask":
            text = str(msg.get("text") or "").strip()[:MAX_QUESTION]
            if not text:
                return
            if not self.ready or self.agent is None:
                await ws.send_json({"type": "notice", "text": self.start_error or "The tool servers are still starting."})
            elif self.busy:
                await ws.send_json({"type": "notice", "text": "The agent is still working on the last question."})
            else:
                self.busy = True
                self._ask_task = asyncio.create_task(self._ask(text))
        elif kind == "approve":
            self.decide(str(msg.get("id") or ""), bool(msg.get("allow")))
        elif kind == "stop":
            await self.stop()
        elif kind == "reset":
            await self.stop()
            if self.agent:
                self.agent.reset()
            self.transcript.clear()
            await self.broadcast({"type": "reset"})
        elif kind == "restart":
            await self.restart()

    async def _ask(self, text: str) -> None:
        mark = len(self.agent.messages)
        await self.emit({"type": "user", "text": text})
        await self.broadcast({"type": "busy", "busy": True})
        try:
            async for ev in self.agent.stream(text):
                if ev["type"] == "approval_needed":
                    # The future exists before the page can see the question, so an answer
                    # can only ever match a request the agent is really waiting on.
                    self.pending[ev["id"]] = asyncio.get_running_loop().create_future()
                await self.emit(ev)
        except asyncio.CancelledError:
            del self.agent.messages[mark:]          # forget the half-finished question
            await self.emit({"type": "stopped"})
            raise
        except Exception as e:
            await self.emit({"type": "error", "message": scrub(e)})
        finally:
            for fut in self.pending.values():
                if not fut.done():
                    fut.set_result(False)
            self.pending.clear()
            self.busy = False
            await self.broadcast({"type": "busy", "busy": False})

    async def stop(self) -> None:
        task = self._ask_task
        if task and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._ask_task = None

    # ---- approvals ------------------------------------------------------------

    def decide(self, call_id: str, allow: bool) -> bool:
        fut = self.pending.get(call_id)
        if fut is None or fut.done():
            return False
        fut.set_result(allow)
        return True

    async def _approve(self, event: dict) -> bool:
        """The agent's approver: wait for the person, deny on timeout or if nobody asked."""
        fut = self.pending.get(event["id"])
        if fut is None:
            return False
        try:
            return bool(await asyncio.wait_for(asyncio.shield(fut), self.approval_timeout))
        except asyncio.TimeoutError:
            return False
        finally:
            self.pending.pop(event["id"], None)      # may already be gone if the question was stopped
