"""
test_report.py — check Lab 06's report server without the AI model: collect
data from all three domains, build the HTML and PDF, then refresh the dashboard.

    python scripts/test_report.py

Exit code 0 = every data source answered, both files were made and the
refresh worked.
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))
from main import Agent  # noqa: E402  (also loads .env)


async def main() -> int:
    agent = Agent(["report"])
    problems = []
    try:
        await agent.connect()
        if "report_collect" not in agent.tools:
            print("Report server didn't start.")
            return 1
        _, s, _ = agent.tools["report_collect"]

        res = await s.call_tool("report_collect", {})
        data = json.loads(res.content[0].text)
        print("Data sources:")
        for key, status in data["digest"]["sources"].items():
            print(f"  {'PASS' if status == 'ok' else 'FAIL'}  {key:<42} {'' if status == 'ok' else status}")
            if status != "ok":
                problems.append(key)

        res = await s.call_tool("report_build", {
            "snapshot_id": data["snapshot_id"], "title": "Connection test report",
            "executive_summary": "Connection test: this report was built without the AI model. "
                                 "Tables are filled from the live APIs."})
        out = json.loads(res.content[0].text)
        print(f"\n  {'PASS' if out.get('html') else 'FAIL'}  HTML  {out.get('html', '')}")
        if out.get("pdf"):
            print(f"  PASS  PDF   {out['pdf']}")
        else:
            print(f"  FAIL  PDF   {out.get('pdf_note', 'not made')}")
            problems.append("pdf")

        # The dashboard can be regenerated with fresh data and no model.
        res = await s.call_tool("report_refresh", {})
        refreshed = json.loads(res.content[0].text)
        ok = bool(refreshed.get("html")) and not res.isError
        print(f"  {'PASS' if ok else 'FAIL'}  Refresh  {refreshed.get('html', '')}")
        if ok:
            print(f"        changes since the build: {refreshed.get('changes')}")
        else:
            problems.append("refresh")
    finally:
        await agent.stack.aclose()
    print("\nReport check passed." if not problems else f"\nProblems: {', '.join(problems)}")
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
