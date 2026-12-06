# Lab 07 — Wrap-up: guardrails and the audit log (3 min)

**Goal:** see the record the agent kept of everything you did today, and what
a production deployment would add on top.

## Step 1 — Read the audit log (1 min)

Every tool call, from Lab 01 onwards, was written to `logs\audit.jsonl`. Look
at the last entries:

```powershell
Get-Content logs\audit.jsonl -Tail 8
```

Each line is one call:

```
{"server": "aci", "tool": "aci_create_filter", "args": {...}, "status": "ok", "ms": 380, "result_chars": 210, "ts": "..."}
```

| Field | What it tells you |
|-------|-------------------|
| `server`, `tool`, `args` | What was called, and with what |
| `status` | `ok`, `error`, or `denied` (you said `n`) |
| `ms` | How long it took |
| `ts` | When |

## Step 2 — Count what happened (1 min)

```powershell
Get-Content logs\audit.jsonl | ConvertFrom-Json | Group-Object status | Select-Object Count, Name
```

You should see `ok` for most of it, plus the `error` from the protected
`common` tenant in Lab 03 and the `denied` where you answered `n`. The log
shows the **refusal** as well as the success.

```powershell
Get-Content logs\audit.jsonl | ConvertFrom-Json | Group-Object server | Select-Object Count, Name
```

This one shows how much of the day went to each system, including the
report server from Lab 06.

> ✅ **Checkpoint:** you can find the Lab 03 change calls, the protected-tenant
> error, and the denied request in the log.

## Step 3 — What stayed out of reach (1 min)

Think back over the labs. Some things were never possible:

| What | Why |
|------|-----|
| The model reading your credentials | The agent holds them. The model only sees tool names, descriptions and results |
| Changing Intersight or Nexus Dashboard | No write tools exist for them, and the keys are limited too |
| Touching `common`, `infra` or `mgmt` | The ACI server refuses, whatever the model asks and whatever you approve |
| A change without you knowing | Every write needed a `y`, and every call is in the log |

## What a production deployment would add

| Today, in the lab | In production |
|-------------------|---------------|
| You type `y` | Approvals go through your change process: a ticket, a second person |
| One APIC admin account | A least-privilege APIC role for the agent |
| Self-signed certificates (`ND_VERIFY_TLS=false`) | Certificates from your CA, verification on |
| An audit file on the jump host | Logs shipped to your SIEM |
| Writes allowed on any tenant but three | `ACI_WRITE_TENANT_PREFIX` or a dedicated tenant, and `ACI_WRITE_MODE=off` where the agent only needs to read |
| No limits on calls | Rate limits and a step limit (`AGENT_MAX_STEPS`) |

## Take it further

The MCP servers you used are ordinary scripts: `intersight_server.py`,
`aci_server.py` and `report_server.py`. Any MCP client can run them, not
only this lab's agent. For example, `.vscode/mcp.json` in this repository
lists the same servers in the format VS Code's own agent mode reads, and
other AI editors such as Cursor use a similar file. Build the tools once,
use them from whichever client your team prefers.

## Recap

| Idea | Where you saw it |
|------|------------------|
| Everything the agent did is recorded | `logs\audit.jsonl`, including refusals |
| Guardrails in layers | Read-only tools and keys, approvals, server-side checks |
| Credentials stay with the agent | The model never saw a key or a token |
| MCP servers are reusable | Any MCP client can run the same scripts |

**You've finished the labs.** Continue to the conclusion.
