"""
seed_aci_endpoints.py — make Lab 05 work: put a real server's vNIC MACs into ACI.

The ACI simulator can't learn endpoints from real traffic, so the Lab 05
question "Server X has an alarm. Where does it connect in ACI?" would end with
"MAC not found". This reads the vNIC MAC addresses of an Intersight server and
creates matching static endpoints (fvStCEp) in a tenant called "prod" (or
<ACI_WRITE_TENANT_PREFIX>prod), each on a leaf port. Then
intersight_get_server_nics -> aci_find_endpoint joins real data.

    python scripts/seed_aci_endpoints.py --server <Intersight server name>
    python scripts/seed_aci_endpoints.py --server srv-1 --server srv-2
    python scripts/seed_aci_endpoints.py --mac 00:25:B5:AA:00:01 --mac 00:25:B5:AA:00:02
    python scripts/seed_aci_endpoints.py --server srv-1 --dry-run     # print, change nothing
    python scripts/seed_aci_endpoints.py --remove                     # delete the prod tenant

With no --server, it uses the server name saved by the test menu (the one
you gave for the Lab 05 vNIC test). Run after the fabric is up
(bootstrap_aci_fabric.py). Safe to re-run: APIC merges. Uses the same
guardrails as the ACI MCP server.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "mcp_servers"))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")
import aci_server as aci  # noqa: E402  (reads .env at import time)

TENANT = os.getenv("ACI_WRITE_TENANT_PREFIX", "") + "prod"
VRF, BD, AP, EPG = "prod-vrf", "prod-bd", "prod-ap", "servers"
GATEWAY = "10.20.0.1/24"


def norm_mac(mac: str) -> str:
    """AA:BB:CC:DD:EE:FF, the form APIC stores and aci_find_endpoint searches for."""
    hexchars = re.sub(r"[^0-9A-Fa-f]", "", mac or "").upper()
    if len(hexchars) != 12:
        raise ValueError(f"Not a MAC address: {mac}")
    return ":".join(hexchars[i:i + 2] for i in range(0, 12, 2))


def macs_from_intersight(server: str) -> list[str]:
    import intersight_server as isv   # only needed here, so --mac works without Intersight set up
    nics = isv.intersight_get_server_nics(server)
    macs = [norm_mac(n["MacAddress"]) for n in nics if n.get("MacAddress")]
    if not macs:
        raise RuntimeError(f"Intersight returned no vNIC MAC addresses for '{server}'.")
    return macs


def leaves() -> list[int]:
    nodes = aci._flat(aci._req("GET", "/api/class/fabricNode.json"))
    ids = sorted(int(n["id"]) for n in nodes if n.get("role") == "leaf" and str(n.get("id", "")).isdigit())
    if not ids:
        raise RuntimeError("No leaf switches are registered. Run: python scripts\\bootstrap_aci_fabric.py")
    return ids


def placement(macs: list[str], leaf_ids: list[int], vlan: int) -> list[dict]:
    """Spread the endpoints over the leaves: leaf, port eth1/10.., and an IP from the BD subnet."""
    out = []
    for i, mac in enumerate(macs):
        out.append({"mac": mac, "leaf": leaf_ids[i % len(leaf_ids)], "port": f"eth1/{10 + i // len(leaf_ids)}",
                    "ip": f"10.20.0.{11 + i}", "vlan": vlan})
    return out


def tenant_body(eps: list[dict]) -> dict:
    mo = aci._mo
    paths = {(e["leaf"], e["port"]): e["vlan"] for e in eps}
    epg_children = [mo("fvRsBd", tnFvBDName=BD)]
    # The EPG is deployed on each port (static path), then each endpoint sits on its port.
    for (leaf, port), vlan in sorted(paths.items()):
        epg_children.append(mo("fvRsPathAtt", tDn=f"topology/pod-1/paths-{leaf}/pathep-[{port}]",
                               encap=f"vlan-{vlan}", mode="regular"))
    for e in eps:
        epg_children.append(mo("fvStCEp", [
            mo("fvRsStCEpToPathEp", tDn=f"topology/pod-1/paths-{e['leaf']}/pathep-[{e['port']}]")],
            mac=e["mac"], ip=e["ip"], encap=f"vlan-{e['vlan']}", type="silent-host"))
    return mo("fvTenant", [
        mo("fvCtx", name=VRF),
        mo("fvBD", [mo("fvRsCtx", tnFvCtxName=VRF), mo("fvSubnet", ip=GATEWAY, scope="private")], name=BD),
        mo("fvAp", [mo("fvAEPg", epg_children, name=EPG)], name=AP),
    ], name=TENANT, descr="Static endpoints for Lab 05 (scripts/seed_aci_endpoints.py)")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--server", action="append", default=[], help="Intersight server name (repeatable)")
    ap.add_argument("--mac", action="append", default=[], help="a MAC address to seed directly (repeatable)")
    ap.add_argument("--vlan", type=int, default=100, help="VLAN for the endpoints (default 100)")
    ap.add_argument("--dry-run", action="store_true", help="print what would be sent, change nothing")
    ap.add_argument("--remove", action="store_true", help="delete the tenant")
    args = ap.parse_args()

    aci._guard_tenant(TENANT)
    print(f"APIC: {aci.URL}   tenant: {TENANT}\n")

    if args.remove:
        if args.dry_run:
            print(f"Would delete uni/tn-{TENANT}")
            return
        aci._req("DELETE", f"/api/mo/uni/tn-{TENANT}.json")
        print(f"Deleted tenant {TENANT}.")
        return

    servers = args.server
    if not servers and not args.mac:
        try:
            saved = json.loads((ROOT / ".lab_menu.json").read_text()).get("server_name", "")
        except (OSError, ValueError):
            saved = ""
        if not saved:
            ap.error("give --server <name> (or --mac), or run the test menu's vNIC test once so a name is saved")
        servers = [saved]

    macs: list[str] = []
    for mac in args.mac:
        macs.append(norm_mac(mac))
    for name in servers:
        found = macs_from_intersight(name)
        print(f"  {name}: {len(found)} vNIC MAC(s) from Intersight")
        macs.extend(found)
    macs = list(dict.fromkeys(macs))                    # same MAC twice would be one endpoint

    eps = placement(macs, leaves(), args.vlan)
    body = tenant_body(eps)
    if args.dry_run:
        print("\nDry run: would POST to uni:\n")
        print(json.dumps(body, indent=2))
        return

    aci._req("POST", "/api/mo/uni.json", json=body)
    print(f"\nCreated tenant {TENANT}: {len(eps)} static endpoint(s) in {EPG}.\n")
    ok = True
    for e in eps:
        rows = aci.aci_find_endpoint(e["mac"])
        found = rows and "result" not in rows[0]
        ok &= bool(found)
        print(f"  {'found    ' if found else 'NOT FOUND'}  {e['mac']}  -> leaf {e['leaf']} {e['port']} "
              f"vlan-{e['vlan']}  {e['ip']}")
    if not ok:
        print("\nSome endpoints weren't found yet. APIC can take a few seconds; check with:")
        print("  python scripts\\mcp_probe.py aci aci_find_endpoint mac=<MAC>")
        sys.exit(1)
    print("\nLab 05 can now follow a server from Intersight to its ACI leaf port.")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, RuntimeError) as e:       # a bad MAC, no leaves, APIC refusing: say so plainly
        print(f"\nERROR: {e}")
        sys.exit(1)
