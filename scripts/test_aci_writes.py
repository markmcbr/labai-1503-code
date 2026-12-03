"""
test_aci_writes.py — scripted check of the ACI write path through MCP, no AI
model involved. Creates a test tenant, checks it, tries the guardrails,
then deletes it. Each step prints PASS or FAIL.

    python scripts/test_aci_writes.py

The tenant is named conntest (or <ACI_WRITE_TENANT_PREFIX>conntest).
Needs ACI_WRITE_MODE=on and ACI_DRY_RUN=false.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))
from main import Agent  # noqa: E402  (also loads .env)

TENANT = os.getenv("ACI_WRITE_TENANT_PREFIX", "") + "conntest"
results: list[bool] = []


def mark(ok: bool, step: str, detail: str = ""):
    results.append(ok)
    print(f"  {'PASS' if ok else 'FAIL'}  {step}" + (f"  — {detail}" if detail else ""))


async def call(session, tool: str, **args):
    """Call one tool. A tool that returns a list comes back as one text block per
    item, so parse each block and rebuild the list."""
    res = await session.call_tool(tool, args)
    blocks = [c.text for c in res.content if getattr(c, "type", "") == "text"]
    text = "\n".join(blocks)
    try:
        parsed = [json.loads(b) for b in blocks]
    except ValueError:
        return (not res.isError), text, text
    if tool in LIST_TOOLS:   # rebuild the list, whether it came as one block or one per item
        data = [x for p in parsed for x in (p if isinstance(p, list) else [p])]
    else:
        data = parsed[0] if parsed else None
    return (not res.isError), data, text


LIST_TOOLS = {"aci_get_tenant", "aci_list_tenants", "aci_list_faults", "aci_query", "aci_find_endpoint"}


def classes(rows) -> set[str]:
    return {r.get("class") for r in rows} if isinstance(rows, list) else set()


async def main():
    if os.getenv("ACI_DRY_RUN", "false").lower() == "true":
        print("ACI_DRY_RUN is true: writes would not reach APIC, so this test can't verify them.")
        print("Set ACI_DRY_RUN=false in .env and run again.")
        sys.exit(1)

    agent = Agent(["aci"])
    try:
        await agent.connect()
        if "aci_create_app_tenant" not in agent.tools:
            print("The ACI write tools aren't offered (ACI_WRITE_MODE=off?). Nothing to test.")
            sys.exit(1)
        _, s, _ = agent.tools["aci_create_app_tenant"]
        print(f"Testing ACI writes in tenant '{TENANT}'\n")

        ok, _, txt = await call(s, "aci_create_app_tenant", tenant=TENANT, vrf="ct-vrf", bridge_domain="ct-bd",
                                gateway="10.99.99.1/24", app_profile="ct-ap", epgs=["web", "db"])
        mark(ok, "create tenant with VRF, BD, subnet, app profile, EPGs web + db", "" if ok else txt[:200])

        ok, _, txt = await call(s, "aci_create_filter", tenant=TENANT, filter_name="ct-https",
                                entries=[{"name": "https", "protocol": "tcp", "port": 443}])
        mark(ok, "create filter ct-https (tcp 443)", "" if ok else txt[:200])
        ok, _, txt = await call(s, "aci_create_contract", tenant=TENANT, contract="ct-web-to-db", filters=["ct-https"])
        mark(ok, "create contract ct-web-to-db", "" if ok else txt[:200])
        ok1, _, t1 = await call(s, "aci_bind_epg_contract", tenant=TENANT, app_profile="ct-ap", epg="db",
                                contract="ct-web-to-db", role="provider")
        ok2, _, t2 = await call(s, "aci_bind_epg_contract", tenant=TENANT, app_profile="ct-ap", epg="web",
                                contract="ct-web-to-db", role="consumer")
        mark(ok1 and ok2, "bind db as provider, web as consumer", "" if ok1 and ok2 else (t1 + t2)[:200])

        time.sleep(1)
        ok, rows, txt = await call(s, "aci_get_tenant", tenant=TENANT)
        found = classes(rows)
        want = {"fvCtx", "fvBD", "fvSubnet", "fvAp", "fvAEPg", "vzFilter", "vzBrCP", "fvRsProv", "fvRsCons"}
        missing = want - found
        mark(ok and not missing, "read back: every object is in APIC",
             f"missing {sorted(missing)}" if missing else f"{len(rows)} objects")

        ok, _, txt = await call(s, "aci_delete_tenant", tenant="common")
        mark(not ok and "protected" in txt, "guardrail: deleting tenant common is refused",
             "" if not ok else "it was NOT refused")

        ok, _, txt = await call(s, "aci_create_bridge_domain", tenant=TENANT, bridge_domain="bad",
                                vrf="ct-vrf", gateway="10.99.99.0")
        mark(not ok and "mask" in txt, "guardrail: a gateway with no mask is refused")

        ok, _, txt = await call(s, "aci_delete_tenant", tenant=TENANT)
        mark(ok, f"delete tenant {TENANT}", "" if ok else txt[:200])
        time.sleep(1)
        ok, rows, _ = await call(s, "aci_list_tenants")
        still = any(r.get("name") == TENANT for r in rows) if isinstance(rows, list) else True
        mark(ok and not still, f"read back: tenant {TENANT} is gone")
    finally:
        await agent.stack.aclose()

    passed = sum(results)
    print(f"\n{passed}/{len(results)} steps passed." + ("" if passed == len(results) else
          f" Check APIC: tenant '{TENANT}' may need deleting by hand."))
    sys.exit(0 if passed == len(results) else 1)


if __name__ == "__main__":
    asyncio.run(main())
