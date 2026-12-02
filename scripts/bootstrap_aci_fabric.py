"""
bootstrap_aci_fabric.py — register every switch the ACI simulator discovers,
wave by wave, until the fabric is up. Run once per pod during staging, before
attendees start (it takes several minutes; the simulator discovers switches
in waves: first leaf -> spines -> remaining leaves).

    python scripts/bootstrap_aci_fabric.py                 # register and wait until active
    python scripts/bootstrap_aci_fabric.py --dry-run       # show what it would register
    python scripts/bootstrap_aci_fabric.py --expect 4      # stop once 4 switches are active

Naming plan: leaves leaf-101, leaf-102, ...  spines spine-201, spine-202, ...
Uses the same code as the aci_register_node MCP tool, with the same checks.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "mcp_servers"))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--leaf-start", type=int, default=101)
    ap.add_argument("--spine-start", type=int, default=201)
    ap.add_argument("--pod", type=int, default=1)
    ap.add_argument("--expect", type=int, default=0, help="stop when this many switches are active")
    ap.add_argument("--poll", type=int, default=30, help="seconds between checks")
    ap.add_argument("--settle", type=int, default=4,
                    help="checks in a row with nothing pending before calling discovery done")
    ap.add_argument("--timeout", type=int, default=1800, help="give up after this many seconds")
    ap.add_argument("--dry-run", action="store_true", help="list what would be registered, change nothing")
    args = ap.parse_args()

    if args.dry_run:
        os.environ["ACI_DRY_RUN"] = "true"
    import aci_server as aci  # imported after setting dry run, which it reads at import time

    start, quiet = time.time(), 0
    print(f"Bootstrapping ACI fabric at {aci.URL}  (leaves from {args.leaf_start}, spines from {args.spine_start})\n")

    while True:
        try:
            m = aci._membership()
        except Exception as e:  # APIC busy or restarting services while switches join
            print(f"[{int(time.time() - start):>4}s] APIC didn't answer ({type(e).__name__}); trying again")
            if time.time() - start > args.timeout:
                print("\nTimed out. Check Fabric > Inventory > Fabric Membership in APIC.")
                sys.exit(1)
            time.sleep(args.poll)
            continue
        used_ids = {int(r["node_id"]) for r in m["registered"] if str(r["node_id"]).isdigit()}
        used_names = {r["name"] for r in m["registered"]}

        for p in m["pending"]:
            role = str(p["role"]).lower()
            if role not in ("leaf", "spine"):
                print(f"  ? {p['serial']}: role '{p['role']}' is not leaf/spine — skipped, register it by hand")
                continue
            nid = args.leaf_start if role == "leaf" else args.spine_start
            while nid in used_ids or f"{role}-{nid}" in used_names:
                nid += 1
            name = f"{role}-{nid}"
            try:
                out = aci.aci_register_node(p["serial"], nid, name, role, args.pod)
                tag = "would register" if out.get("dry_run") else "registered"
                print(f"  + {tag} {p['serial']} ({p.get('model') or role}) as {name}")
                used_ids.add(nid)
                used_names.add(name)
            except Exception as e:
                print(f"  ! {p['serial']}: {e}")

        if args.dry_run:
            print("\nDry run: nothing was changed. Only the switches discovered so far are shown;")
            print("the next waves appear after these are registered for real.")
            return

        switches = m["registered"]
        active = [r for r in switches if r["state"] == "active"]
        print(f"[{int(time.time() - start):>4}s] switches registered: {len(switches)}, active: {len(active)}, "
              f"pending: {len(m['pending'])}")

        quiet = quiet + 1 if not m["pending"] else 0
        all_active = switches and len(active) == len(switches)
        if args.expect and len(active) >= args.expect:
            break
        if not args.expect and all_active and quiet >= args.settle:
            break
        if time.time() - start > args.timeout:
            print("\nTimed out. Check Fabric > Inventory > Fabric Membership in APIC.")
            sys.exit(1)
        time.sleep(args.poll)

    print("\nFabric is up:")
    for r in sorted(aci._membership()["registered"], key=lambda r: int(r["node_id"])):
        print(f"  {r['node_id']:>5}  {r['name']:<12} {r['role'] or '':<6} {r['serial']:<16} {r['state']}")


if __name__ == "__main__":
    main()
