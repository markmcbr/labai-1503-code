# Lab 02 — Monitor ACI (7 min)

**Goal:** add a second MCP server, ACI, and let the agent turn a long list of
faults into a short list of things to do.

## What you'll learn

- **Adding a domain is adding a server.** The agent and the model don't
  change. Only the tool list gets longer.
- **The model is good at summarizing, and bad at inventing facts you didn't
  give it.** Every number in the answer should trace back to a tool call.
- **Tool tags tell you what a tool can do** before you use it: `[read ]` or
  `[WRITE]`.

## Step 1 — Look at the ACI tools (1 min)

Open `mcp_servers/aci_server.py` and find `aci_list_faults`:

```python
@mcp.tool(annotations=READ)
def aci_list_faults(severity: str = "", top: int = 25) -> list[dict]:
    """Active faults, most severe first. severity: optional — critical, major, minor, warning."""
```

It's the same shape as the Intersight tool in Lab 01: a docstring the model
reads, arguments the model fills in, and `annotations=READ`. Different
system, same pattern.

## Step 2 — Start the agent with ACI (1 min)

```powershell
python agent\main.py --servers aci
```

Expected:

```
✓ aci: 22 tools
```

Type `/tools`. Seven tools are tagged `[read ]`. The other fifteen are tagged
`[WRITE]`: creates, bindings, deletes and switch registration. You'll use
those in Lab 03. For now, notice that **the agent shows you what each tool can
do before you ask anything**.

## Step 3 — Ask how healthy the fabric is (3 min)

```
How healthy is the fabric? Summarize the top 3 faults and what to do.
```

Watch the cyan lines:

```
→ aci.aci_get_fabric_health({})
  ← ok in 410 ms: {"fabric": ..., "tenants": [...
→ aci.aci_list_faults({"top": 25})
  ← ok in 520 ms: [{"severity": "major", "code": "F...
```

The model called two tools without being told which. It asked for the health
score, then for the faults, then wrote the summary.

Read the answer against the cyan lines:

1. Is the **health score** in the answer the same number as in the
   `aci_get_fabric_health` result?
2. Are the **three faults** in the answer really in the `aci_list_faults`
   result? Look at each fault's `code` and `dn`.

> ✅ **Checkpoint:** the answer names a health score and three faults, and
> each one matches a cyan result line.

## Step 4 — Check it in APIC (1 min)

Open the APIC GUI on your pod and go to **System → Faults**. The same faults
should be at the top of the list. The agent didn't read a screenshot of the
GUI. It called the same REST API the GUI uses.

## Step 5 — Drill down (1 min)

The faults come from a tenant that someone configured badly. Ask:

```
Which tenant are most of these faults in? Look inside it and tell me what is misconfigured.
```

You'll see `aci_get_tenant({"tenant": "legacy"})`, and the model explains what
it found: for example a bridge domain that points to a VRF that doesn't
exist, or an EPG with no bridge domain. It's reading configuration objects
and spotting what doesn't line up.

Type `/quit`.

> 💡 **A real fabric has hundreds of faults.** Yours has a handful, seeded so
> the lab has something to find. The steps are the same either way:
> health, faults, drill down.

## Recap

| Concept | Where you saw it |
|---------|------------------|
| Adding a domain | One more server, 22 more tools, no change to the agent |
| Same tool pattern | `aci_list_faults` looks like `intersight_list_alarms` |
| Read vs write tools | `/tools` tags: 7 `[read ]`, 15 `[WRITE]` |
| Grounding | Every number in the answer matched a tool result |

> 🔌 **What the API gave us:** APIC's REST API returned the health score, every
> fault and the whole tenant configuration as structured data, in the same
> object model the GUI uses. That's why a thin MCP wrapper was enough.

**Next:** Lab 03 — use the ACI write tools, with approval.
