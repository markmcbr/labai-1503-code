# Lab 05 — Cross-domain troubleshooting (10 min)

**Goal:** ask one plain-English question and watch the agent answer it with
data from Intersight, ACI and Nexus Dashboard, chaining the tools itself.

## What you'll learn

- **The model plans across systems.** It can use what one tool returns (a MAC
  address) as the input to a tool in another domain.
- **You don't write glue code.** No script joins Intersight to ACI. The tool
  descriptions are enough.
- **Check the chain, not just the answer.** The cyan lines are the evidence.

## Step 1 — Start with every server (1 min)

```powershell
python agent\main.py
```

Expected:

```
✓ intersight: 6 tools
✓ aci: 22 tools
✓ nd: <n> tools        (the count your ND reports)
✓ report: 3 tools
```

Type `/tools` and find the pieces this lab uses:

| Domain | Tools | What they give the agent |
|--------|-------|--------------------------|
| Intersight | `intersight_get_server`, `intersight_get_server_nics` | The server's details and its vNIC MAC addresses |
| ACI | `aci_find_endpoint`, `aci_get_fabric_health` | Where a MAC attaches (leaf and port) and fabric health |
| Nexus Dashboard | the fabric summary and anomaly tools | Fabric health and anomalies |

## Step 2 — Ask the question (4 min)

Use the server name from Lab 01 (or the one your instructor gave you):

```
Server <SERVER_NAME> has an alarm. Where does it connect in ACI, and is the fabric healthy there and in Nexus Dashboard?
```

Watch the chain build as it runs. It looks like this:

```
→ intersight.intersight_get_server({"name": "<SERVER_NAME>"})
→ intersight.intersight_get_server_nics({"name": "<SERVER_NAME>"})
→ aci.aci_find_endpoint({"mac": "00:25:B5:..."})
→ aci.aci_get_fabric_health({})
→ nd.time_now({})
→ nd.<fabric summary and anomalies tools>
```

Read it as a story:

1. **Intersight:** what is this server, and which vNICs does it have?
2. **ACI:** the vNIC's MAC address goes into `aci_find_endpoint`, which says
   which leaf and port it's on.
3. **ACI and ND:** is the fabric healthy there, and what does Nexus Dashboard
   say about the same fabric?

The MAC address in step 2 came from step 1. **You didn't tell the agent to
do that.**

> ✅ **Checkpoint:** the answer names a leaf and port for the server, and
> reports health from both ACI and Nexus Dashboard.

## Step 3 — Check the join (2 min)

The link between Intersight and ACI is the MAC address. Check it yourself.
In APIC, go to **Tenants → prod → Application Profiles → prod-ap → Application
EPGs → servers → Static Endpoints**. The MAC addresses of your server's
vNICs are listed, each on a leaf port. Compare one with the `MacAddress`
value in the `intersight_get_server_nics` result.

> 💡 **Why static endpoints?** The ACI simulator can't learn endpoints from
> real traffic. Your pod was staged with the server's MACs as static
> endpoints, so ACI can answer. The Intersight data is real; the attachment
> point is staged.

## Step 4 — Make it show its evidence (2 min)

Ask:

```
For each statement in your last answer, name the tool call that it came from.
```

The model maps each claim to a tool and its result. If it can't find one for
a statement, that statement shouldn't be trusted. This is the habit to keep
with any agent: **the tool calls are the source of truth, not the prose.**

## Step 5 — Change the question (1 min)

Ask a variation and watch whether the chain changes:

```
Same server, but only tell me about ACI. Skip Nexus Dashboard.
```

It drops the ND calls. The plan follows the question.

Type `/quit`.

## Recap

| Concept | Where you saw it |
|---------|------------------|
| Chaining across domains | Intersight → ACI → ND in one question |
| Output of one tool feeds another | The MAC from `intersight_get_server_nics` into `aci_find_endpoint` |
| No glue code | The tool descriptions were enough |
| Evidence | The cyan tool lines, and "name the tool call" |

> 🔌 **What the API gave us:** three platforms, three different ways to
> authenticate: Intersight signs each request with an API key, APIC logs in
> and uses a session cookie, and Nexus Dashboard takes an API key in a
> header. All three returned structured data the agent could join on a MAC
> address. Mature, consistent APIs are what make a cross-domain question
> possible.

**Next:** Lab 06 — build an environment report.
