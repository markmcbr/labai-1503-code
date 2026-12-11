"""
bootstrap_aci_fabric.py — register every switch the ACI simulator discovers,
wave by wave, until the fabric is up. Run once per pod during staging, before
attendees start (it takes several minutes; the simulator discovers switches
in waves: first leaf -> spines -> remaining leaves).

    python scripts/bootstrap_aci_fabric.py                 # register and wait until active
    python scripts/bootstrap_aci_fabric.py --dry-run       # show what it would register
    python scripts/bootstrap_aci_fabric.py --expect 4      # stop once 4 switches are active and none is waiting

Naming plan: leaves leaf-101, leaf-102, ...  spines spine-201, spine-202, ...
Uses the same code as the aci_register_node MCP tool, with the same checks.

While it runs it keeps logs/bootstrap-status.json up to date (state, how many switches
are registered and active, the last message), so a menu or a UI can show progress
without reading this script's text output. A dry run does not write it.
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

STATUS_FILE = ROOT / "logs" / "bootstrap-status.json"
_write_status_file = True      # a dry run changes nothing, including this file


def describe_error(e: Exception) -> str:
    """'HTTPError 401' rather than just 'HTTPError': a 401 means the APIC password is wrong,
    a 503 means the APIC is still starting. The two need different fixes."""
    code = getattr(getattr(e, "response", None), "status_code", None)
    return f"{type(e).__name__} {code}" if code else type(e).__name__


def write_status(state: str, message: str = "", **fields) -> None:
    """Record progress: state is running, done or failed. Written to a temp file and then
    swapped in, so a reader never sees half a file. Never stops the bootstrap."""
    if not _write_status_file:
        return
    try:
        STATUS_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATUS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps({"state": state, "message": message, "updated": time.time(),
                                   "pid": os.getpid(), **fields}), encoding="utf-8")
        os.replace(tmp, STATUS_FILE)
    except OSError:
        pass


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

    global _write_status_file
    if args.dry_run:
        os.environ["ACI_DRY_RUN"] = "true"
        _write_status_file = False
    import aci_server as aci  # imported after setting dry run, which it reads at import time

    start, quiet, skipped = time.time(), 0, set()
    print(f"Bootstrapping ACI fabric at {aci.URL}  (leaves from {args.leaf_start}, spines from {args.spine_start})\n")
    write_status("running", "Starting", started=start, registered=0, active=0, pending=0)

    while True:
        try:
            m = aci._membership()
        except Exception as e:  # APIC busy or restarting services while switches join
            why = describe_error(e)
            print(f"[{int(time.time() - start):>4}s] APIC didn't answer ({why}); trying again")
            if time.time() - start > args.timeout:
                print("\nTimed out. Check Fabric > Inventory > Fabric Membership in APIC.")
                write_status("failed", "Timed out: the APIC did not answer", started=start)
                sys.exit(1)
            write_status("running", f"The APIC did not answer ({why}); trying again", started=start)
            time.sleep(args.poll)
            continue
        used_ids = {int(r["node_id"]) for r in m["registered"] if str(r["node_id"]).isdigit()}
        used_names = {r["name"] for r in m["registered"]}

        # Only switches count as waiting: each serial once, and only leaf or spine. Anything else
        # is mentioned once and then ignored, so it cannot keep the bootstrap waiting.
        pending, seen = [], set()
        for p in m["pending"]:
            if p["serial"] in seen:
                continue
            seen.add(p["serial"])
            if str(p["role"]).lower() not in ("leaf", "spine"):
                if p["serial"] not in skipped:
                    skipped.add(p["serial"])
                    print(f"  ? {p['serial']}: role '{p['role']}' is not leaf/spine — skipped, register it by hand")
                continue
            pending.append(p)

        for p in pending:
            role = str(p["role"]).lower()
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
              f"pending: {len(pending)}")
        write_status("running", "Waiting for switches to be discovered and become active", started=start,
                     registered=len(switches), active=len(active), pending=len(pending))

        quiet = quiet + 1 if not pending else 0
        all_active = switches and len(active) == len(switches)
        # With --expect, stop as soon as that many are active and none is still waiting to be
        # registered (a switch found in this very check was only just registered, so look again).
        if args.expect and len(active) >= args.expect and not pending:
            break
        if not args.expect and all_active and quiet >= args.settle:
            break
        if time.time() - start > args.timeout:
            print("\nTimed out. Check Fabric > Inventory > Fabric Membership in APIC.")
            write_status("failed", "Timed out before every switch was active", started=start,
                         registered=len(switches), active=len(active), pending=len(m["pending"]))
            sys.exit(1)
        time.sleep(args.poll)

    print("\nFabric is up:")
    final = sorted(aci._membership()["registered"], key=lambda r: int(r["node_id"]))
    for r in final:
        print(f"  {r['node_id']:>5}  {r['name']:<12} {r['role'] or '':<6} {r['serial']:<16} {r['state']}")
    write_status("done", "Fabric is up", started=start, registered=len(final),
                 active=sum(r["state"] == "active" for r in final), pending=0)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except BaseException as e:          # a crash or Ctrl+C must not leave the status saying "running"
        write_status("failed", "Stopped" if isinstance(e, KeyboardInterrupt) else f"{type(e).__name__}: {e}"[:200])
        raise
