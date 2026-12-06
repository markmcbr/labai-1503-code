"""
seed_aci_faults.py — give the ACI simulator a few misconfigurations to find (Lab 02).

A healthy simulator has almost no faults, so "summarize the top faults" would
have nothing to summarize. This creates a tenant named "legacy" (or
<ACI_WRITE_TENANT_PREFIX>legacy) holding configuration mistakes an engineer
would plausibly leave behind:

  * a bridge domain that points at a VRF that doesn't exist
  * an EPG that points at a bridge domain that doesn't exist
  * an EPG bound to a leaf node that isn't in the fabric (invalid static path)
  * an EPG attached to a physical domain that doesn't exist

APIC raises a fault for each. Run it once per pod during staging, after the
fabric is up (bootstrap_aci_fabric.py).

    python scripts/seed_aci_faults.py              # create the tenant, then list the faults it caused
    python scripts/seed_aci_faults.py --dry-run    # print what it would send
    python scripts/seed_aci_faults.py --remove     # delete the tenant again

Safe to re-run: APIC merges. Uses the same guardrails as the ACI MCP server
(protected tenants, tenant prefix).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "mcp_servers"))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")
import aci_server as aci  # noqa: E402  (reads .env at import time)

TENANT = os.getenv("ACI_WRITE_TENANT_PREFIX", "") + "legacy"


def tenant_body() -> dict:
    """The whole tenant as one APIC object, with its deliberate mistakes."""
    mo = aci._mo
    return mo("fvTenant", [
        mo("fvCtx", name="legacy-vrf"),
        # 1. a bridge domain tied to a VRF that doesn't exist
        mo("fvBD", [mo("fvRsCtx", tnFvCtxName="vrf-that-was-deleted"),
                    mo("fvSubnet", ip="172.16.50.1/24", scope="private")], name="bd-orphan"),
        # a healthy bridge domain for the EPGs to (not) use
        mo("fvBD", [mo("fvRsCtx", tnFvCtxName="legacy-vrf"),
                    mo("fvSubnet", ip="172.16.60.1/24", scope="private")], name="bd-ok"),
        mo("fvAp", [
            # 2. an EPG tied to a bridge domain that doesn't exist
            mo("fvAEPg", [mo("fvRsBd", tnFvBDName="bd-that-was-removed")], name="epg-no-bd"),
            # 3. an EPG bound to leaf 199, which isn't in the fabric
            mo("fvAEPg", [mo("fvRsBd", tnFvBDName="bd-ok"),
                          mo("fvRsPathAtt", tDn="topology/pod-1/paths-199/pathep-[eth1/1]",
                             encap="vlan-300", mode="regular")], name="epg-bad-path"),
            # 4. an EPG attached to a physical domain that doesn't exist
            mo("fvAEPg", [mo("fvRsBd", tnFvBDName="bd-ok"),
                          mo("fvRsDomAtt", tDn="uni/phys-domain-that-was-never-made")], name="epg-no-domain"),
        ], name="legacy-ap"),
    ], name=TENANT, descr="Seeded misconfigurations for Lab 02 (scripts/seed_aci_faults.py)")


def tenant_faults() -> list[dict]:
    rows = aci._flat(aci._req(
        "GET", f'/api/class/faultInst.json?query-target-filter=wcard(faultInst.dn,"tn-{TENANT}/")'
               "&order-by=faultInst.severity|desc"))
    return [{k: r.get(k) for k in ("severity", "code", "descr", "dn")} for r in rows]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="print what would be sent, change nothing")
    ap.add_argument("--remove", action="store_true", help="delete the tenant")
    ap.add_argument("--wait", type=int, default=20, help="seconds to wait for faults to appear (default 20)")
    args = ap.parse_args()

    aci._guard_tenant(TENANT)
    print(f"APIC: {aci.URL}   tenant: {TENANT}\n")

    if args.remove:
        if args.dry_run:
            print(f"Would delete uni/tn-{TENANT}")
            return
        aci._req("DELETE", f"/api/mo/uni/tn-{TENANT}.json")
        print(f"Deleted tenant {TENANT}. Its faults clear within a minute.")
        return

    body = tenant_body()
    if args.dry_run:
        print("Dry run: would POST to uni:\n")
        print(json.dumps(body, indent=2))
        return

    aci._req("POST", "/api/mo/uni.json", json=body)
    print(f"Created tenant {TENANT} with 4 deliberate mistakes. Waiting up to {args.wait}s for APIC to raise faults...\n")

    faults, waited = [], 0
    while waited <= args.wait:
        faults = tenant_faults()
        if len(faults) >= 3:
            break
        time.sleep(5)
        waited += 5

    if not faults:
        print("No faults appeared yet. APIC can take a minute; check again with:")
        print("  python scripts\\mcp_probe.py aci aci_list_faults top=10")
        sys.exit(1)
    print(f"{len(faults)} fault(s) raised under {TENANT}:")
    for f in faults:
        print(f"  {str(f['severity']):<9} {str(f['code']):<7} {str(f['descr'])[:90]}")
    if len(faults) < 3:
        print("\nFewer faults than expected: re-run in a minute, or check Faults in the APIC GUI.")
    print("\nLab 02 now has something to summarize.")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, RuntimeError) as e:       # APIC refusing, a protected tenant name: say so plainly
        print(f"\nERROR: {e}")
        sys.exit(1)
