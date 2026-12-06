# Lab 06 — Build a dashboard you can regenerate (10 min)

**Goal:** have the agent turn your whole pod into an HTML and PDF dashboard,
then fix a problem and regenerate it to see the numbers move.

## What you'll learn

- **Code handles the facts, the model handles the story.** The report server
  collects data straight from the APIs and builds every table and KPI card from
  it. The model writes only the summary, findings and recommendations.
- **A dashboard is something you run again, not a document you write once.**
  One tool call regenerates it from live data.
- **An MCP server doesn't have to wrap infrastructure.** This one adds a
  capability (making reports) that any MCP client could reuse.
- **Writing local files isn't the same as changing the network.** These tools
  don't ask for approval, but every call still lands in the audit log.

## Step 1 — Meet the report tools (1 min)

Start the agent with all servers:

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

Type `/tools` and find the three report tools:

```
  [read ] report_collect  (report)
  [local] report_build    (report)
  [local] report_refresh  (report)
```

| Tool | What it does | Who supplies the content |
|------|--------------|--------------------------|
| `report_collect` | Calls Intersight, ACI and ND, saves an exact **snapshot**, and hands the model a short **digest** | Code |
| `report_build` | Turns the snapshot into HTML and PDF | Code builds the tables and cards; the model supplies the summary text |
| `report_refresh` | Collects fresh data and regenerates the dashboard, keeping the model's text | Code only |

`[local]` means the tool writes files on the jump host only, so there's no
approval prompt.

## Step 2 — Ask for the dashboard (3 min)

```
Create an environment health report for my pod covering health, inventory and topology. Title it "Pod health report".
```

Watch the two calls:

```
→ report.report_collect({"scope": ["health", "inventory", "topology"]})
  ← ok in 2400 ms: { "snapshot_id": "20261108-140422-a1b2", "digest": { ...
→ report.report_build({"snapshot_id": "20261108-140422-a1b2", "title": "Pod health report",
                        "executive_summary": "The ACI fabric health score is ...", ...})
  ← ok in 3100 ms: { "html": "...\reports\...html", "pdf": "...\reports\...pdf", "dashboard": "...\reports\dashboard.html" }
```

Look closely at the second call. The model passes only **text**: a title, a
summary, findings and recommendations. It never passes the tables or the
numbers. Those come from the snapshot, so a number can't be mistyped on the
way into the report.

> ✅ **Checkpoint:** the agent's answer lists an `html` and a `pdf` path.

Keep the agent running for Step 4.

## Step 3 — Open the dashboard (2 min)

In a **second** terminal in the same folder, open the stable copy:

```powershell
ii reports\dashboard.html
ii reports\dashboard.pdf
```

Every build also saves `dashboard.html` and `dashboard.pdf`, so there's always
one file to open or share. Scan it from the top:

| Section | Where it comes from |
|---------|---------------------|
| KPI cards: ACI health, ACI faults, Intersight alarms, servers, nodes | Counted by code from the snapshot |
| Executive summary, Findings and recommendations (yellow boxes, **AI-written**) | The model, writing from the digest |
| Health: ACI health and faults, Intersight alarms, ND fabrics and anomalies | APIs, through `report_collect` |
| Inventory: UCS servers, ACI fabric nodes | APIs |
| Topology: ACI fabric diagram, ND topology | APIs, drawn by code |
| Data sources | Which API call filled each section, and when |

Cards with an orange top edge need attention: low health, or critical and major
faults and alarms. This is the first snapshot, so the cards say there's nothing
to compare with yet.

**Fact-check the AI:** pick one number in the executive summary, such as the
fabric health score or a fault count, and find it on a card or in the tables
below. It should match. If it doesn't, the yellow "verify against the data below"
label is doing its job.

## Step 4 — Fix a problem, then refresh (3 min)

Remember the broken `legacy` tenant from Lab 02? Back in the agent, remove it
and regenerate the dashboard:

```
Delete the legacy tenant, then refresh the dashboard.
```

You'll be asked to approve the delete (`y`). Then:

```
→ aci.aci_delete_tenant({"tenant": "legacy"})
→ report.report_refresh({})
  ← ok in 3000 ms: { "changes": {"ACI faults": {"before": "6", "now": "1"}, ...
```

Reload `reports\dashboard.html` (and open the PDF again). Compare with Step 3:

- The **ACI faults** card dropped, with a green ▼ showing by how much.
- The **ACI fabric health** card may have risen.
- A yellow label on the AI-written boxes says when that text was written and
  that it's from earlier data.

The tables updated too, because the code collected everything again. The model
wasn't involved in that, and it didn't have to be.

> 💡 **Fault counts take a moment to settle.** If the cards haven't moved,
> wait ten seconds and ask: `Refresh the dashboard.`

> ✅ **Checkpoint:** at least one card shows a change since the first snapshot.

## Step 5 — Bring the story up to date (1 min)

The numbers are fresh but the text still describes the old data. Ask:

```
Rewrite the executive summary for the refreshed data and rebuild the dashboard.
```

The agent calls `report_build` again with the snapshot from the refresh. The
stale label is gone, and the cards still show the change against the first
snapshot.

Type `/quit`.

## Recap

| Idea | Where you saw it |
|------|------------------|
| Code handles facts, model handles narrative | Cards and tables from the snapshot; yellow AI-written boxes |
| One question, two tool calls | `report_collect` → `report_build` |
| Regenerate, don't rewrite | `report_refresh` re-collects and re-renders with no model |
| The cards show change | ▲/▼ against the previous snapshot |
| Local writes, no approval, still audited | `[local]` tag; `logs\audit.jsonl` |

> 🔌 **What the API gave us:** a dashboard is only as good as its data source.
> Three platforms with documented APIs and consistent JSON meant a few
> collectors were enough, and the same collectors feed a one-off report, a
> refresh, or a scheduled job later.

> 💡 **Optional:** open the newest file in `reports\.snapshots\`. That JSON is
> everything the dashboard was built from: the exact API data, kept for audit.

**Next:** Lab 07 — wrap-up: guardrails and the audit log.
