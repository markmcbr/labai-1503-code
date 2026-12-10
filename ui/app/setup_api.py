"""
setup_api.py - the setup checklist behind the web page.

It wraps the same steps the terminal checklist uses (scripts/lab_setup_core.py): a status
for each step, a Run button that does the work on a background thread, and a way to save
the two values the attendee types in (the ACI password and the Nexus Dashboard API key).
No value is ever returned, echoed or logged; the page is told only how many characters
were saved.
"""
from __future__ import annotations

import threading

import lab_setup_core as setup_core


class SetupJobs:
    def __init__(self):
        self._lock = threading.Lock()
        self._running: dict[str, threading.Thread] = {}
        self._last: dict[str, setup_core.Status] = {}      # what the last Run of each step said

    def steps(self) -> list[dict]:
        out = []
        for step in setup_core.steps():
            st = step.status()
            with self._lock:
                busy = step.id in self._running and self._running[step.id].is_alive()
                last = self._last.get(step.id)
            out.append({
                "id": step.id, "title": step.title, "how": step.how, "manual": step.manual,
                "env_key": step.env_key,
                # the password is typed hidden, the Nexus Dashboard key shows so a paste can be checked
                "secret": step.env_key == "APIC_PASSWORD",
                "state": setup_core.RUNNING if busy else st.state,
                "detail": "Working..." if busy else st.detail,
                "message": ({"state": last.state, "detail": last.detail, "lines": last.lines}
                            if last and not busy else None),
            })
        return out

    def run(self, step_id: str) -> tuple[int, dict]:
        step = next((s for s in setup_core.steps() if s.id == step_id), None)
        if step is None:
            return 404, {"error": "No such step"}
        with self._lock:
            if step_id in self._running and self._running[step_id].is_alive():
                return 409, {"error": "That step is already running"}

            def work():
                try:
                    result = step.action()
                except Exception as e:      # shown on the page; never include values
                    result = setup_core.Status(setup_core.FAILED, f"{type(e).__name__}: {str(e)[:200]}")
                with self._lock:
                    self._last[step_id] = result

            t = threading.Thread(target=work, daemon=True)
            self._running[step_id] = t
            t.start()
        return 202, {"started": step_id}

    @staticmethod
    def save(key: str, value: str) -> tuple[int, dict]:
        try:
            count = setup_core.set_env_value(key, value)
        except ValueError as e:
            return 400, {"error": str(e)}
        return 200, {"saved": key, "characters": count}      # never the value


def fabric() -> dict:
    """The ACI fabric bootstrap in numbers, for the progress bar."""
    data = setup_core._read_json(setup_core.BOOTSTRAP_STATUS) or {}
    st = setup_core.bootstrap_status()
    return {"state": st.state, "detail": st.detail,
            "registered": int(data.get("registered") or 0), "active": int(data.get("active") or 0),
            "pending": int(data.get("pending") or 0), "started": data.get("started")}
