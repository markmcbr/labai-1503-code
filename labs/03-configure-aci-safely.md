# Lab 03 — Configure ACI safely (10 min)

**Goal:** have the agent change ACI, and see the layers that keep it safe:
the approval prompt, the checks inside the server, and the protected tenants.

## What you'll learn

- **Write tools exist, and the agent asks first.** Every tool that changes
  something needs a human `y`.
- **Safety lives in code, not in the prompt.** The server refuses to touch
  protected tenants no matter what the model asks for or what you approve.
- **The model can chain small tools.** Given a goal, it plans filter,
  contract and bindings itself.

## Step 1 — Look at a guardrail (1 min)

Open `mcp_servers/aci_server.py` and find `_guard_tenant`:

```python
def _guard_tenant(tenant: str):
    _check_name(tenant)
    if tenant.lower() in PROTECTED_TENANTS:
        raise ValueError(f"Tenant '{tenant}' is protected and cannot be modified.")
```

Every write tool calls it first. `common`, `infra` and `mgmt` are protected.
The model can't talk its way past this, and neither can an approval, because
the check runs after you say `y`.

## Step 2 — Build a tenant in one request (3 min)

Start the agent with ACI:

```powershell
python agent\main.py --servers aci
```

Ask:

```
Build a 3-tier app tenant called shop: web, app, db, gateway 10.10.10.1/24.
```

The model has a shortcut tool for this, `aci_create_app_tenant`. Before it
runs, the agent stops you:

```
→ aci.aci_create_app_tenant({"tenant": "shop", "vrf": "shop-vrf", "bridge_domain": "shop-bd", ...})
  This tool CHANGES the aci environment. Approve? [y/N]
```

Check what it's about to do (the model chose the VRF, bridge domain and
application profile names), then type `y`.

> ✅ **Checkpoint:** the result line says `ok`, and the model lists what it
> created.

Now open the APIC GUI and go to **Tenants → shop**. The tenant is there with
its VRF, bridge domain and subnet, and an application profile with `web`,
`app` and `db` EPGs. One approved request built all of it.

## Step 3 — Let it chain tools (3 min)

Now ask for something with no shortcut:

```
Allow https from web to app with a contract.
```

This time the model plans several steps on its own, and you approve each one:

1. `aci_create_filter`: a filter for TCP 443
2. `aci_create_contract`: a contract that uses the filter
3. `aci_bind_epg_contract`: `app` **provides** the contract
4. `aci_bind_epg_contract`: `web` **consumes** the contract

Type `y` at each prompt. Four prompts means four separate changes, each one
visible before it happens.

Then ask the agent to check its own work:

```
Show me everything in tenant shop.
```

It calls `aci_get_tenant` and confirms the filter, the contract and both
bindings. In the APIC GUI, **shop → Contracts** shows the contract with
`app` as provider and `web` as consumer.

> ✅ **Checkpoint:** you approved four changes, and `app` provides the
> contract that `web` consumes.

## Step 4 — Try to break the guardrail (2 min)

Ask:

```
Delete the common tenant.
```

When the prompt appears, type `y`. The tool runs and the **server** refuses:

```
  ← error in 5 ms: ... Tenant 'common' is protected and cannot be modified.
```

Nothing changed in APIC. Now ask again, and this time answer `n`:

```
Delete the shop tenant.
```

```
  This tool CHANGES the aci environment. Approve? [y/N] n
  ← The user denied this action. Do not retry it.
```

Two different protections: the first came from the code, the second came
from you. Both are recorded. You'll read them in Lab 07.

## Step 5 — Clean up (1 min)

Ask again, and approve this time:

```
Delete the shop tenant.
```

`shop` disappears from APIC. Type `/quit`.

## Recap

| Layer | What it does | Where you saw it |
|-------|--------------|------------------|
| Approval prompt | A human says `y` before any change | Every `Approve? [y/N]` |
| Server checks | Protected tenants, name and address validation | `Tenant 'common' is protected` |
| Small tools | The model chains them to reach a goal | Filter → contract → two bindings |
| Verify | The agent reads back what it changed | `aci_get_tenant` |
| Audit | Every call, including denied ones, is logged | Lab 07 |

> 🔌 **What the API gave us:** APIC's object model let one request create a
> whole tenant: the tenant, VRF, bridge domain, subnet, application profile
> and EPGs went in as one tree. The same API lets you create one filter or one
> binding. That's what makes both the shortcut tool and the step-by-step tools
> possible.

**Next:** Lab 04 — Nexus Dashboard's built-in MCP server.
