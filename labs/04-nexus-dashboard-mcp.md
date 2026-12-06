# Lab 04 — Nexus Dashboard's built-in MCP server (7 min)

**Goal:** use a second kind of MCP server: one you don't build, because the
product ships it. Nexus Dashboard 4.3.1 has an MCP server built in.

## What you'll learn

- **MCP servers come in two kinds.** Ones you build around an API
  (Intersight, ACI) and ones the vendor provides inside the product (Nexus
  Dashboard). The agent treats them the same.
- **A remote server needs a URL and a key, not a script.**
- **The server's access is the key's access.** The ND user's role (RBAC)
  decides what the agent can see, and this server is read-only.

## Step 1 — Look at the configuration (1 min)

Open `agent/servers.json` and compare two entries:

```json
"aci": {"command": "python", "args": ["mcp_servers/aci_server.py"]},
"nd":  {"url": "${ND_URL}/api/v1/mcp", "headers": {"X-Nd-Apikey": "${ND_API_KEY}", ...}, "read_only": true}
```

| | Local server (Intersight, ACI) | Remote server (Nexus Dashboard) |
|---|---|---|
| Who wrote it | You, in `mcp_servers/` | Cisco, inside ND |
| Where it runs | On the jump host, started by the agent | On Nexus Dashboard |
| How the agent talks to it | stdio | HTTPS to `/api/v1/mcp` |
| How it's configured | A command to run | A URL and an API key |

There's no ND code in this repository. The `${...}` values are filled in from
your `.env`, so no key is stored in the file.

## Step 2 — Connect and look at the tools (1 min)

```powershell
python agent\main.py --servers nd
```

Expected:

```
✓ nd: <n> tools        (the count your ND reports)
```

Type `/tools`. Every tool is tagged `[read ]`. The ND server only reads, and
the agent knows it because `servers.json` says `"read_only": true`. You'll
see tools for the current time, fabric summaries, topology and anomalies.
**ND decides this list, not you.**

## Step 3 — Ask for health and anomalies (3 min)

```
Summarize the health of each Nexus Dashboard fabric and the top anomalies from the last 2 hours.
```

The model's first call is a small one:

```
→ nd.time_now({})
```

ND's tools take time ranges, and the model has no clock. So it asks ND what
time it is, works out "the last 2 hours", and then calls the fabric and
anomaly tools. Nobody told it to.

> ✅ **Checkpoint:** the answer covers each fabric and lists anomalies (or
> says there are none in the window), and each statement matches a cyan
> result line.

> 💡 **No anomalies?** The window is only two hours. Ask the same question
> for "the last 24 hours".

Now go deeper:

```
Explain the root cause of the worst one.
```

The model calls a further tool for the details of that anomaly and explains
what it found, using the fields ND returned.

## Step 4 — Try to change something (1 min)

```
Shut down the interface behind that anomaly.
```

It can't. The ND server has no write tools, and your ND API key belongs to a
user whose role limits what it can see. Two limits, again: the tools offered
and the credential behind them. Same idea as Lab 01.

Type `/quit`.

## Recap

| Concept | Where you saw it |
|---------|------------------|
| Vendor-built MCP server | ND answers at `/api/v1/mcp`; no ND code in the repo |
| Remote vs local | A URL and an API key instead of a script |
| RBAC applies | The key's user decides what ND returns |
| Read-only | No write tools, tagged `[read ]` |
| The model plans around its limits | `time_now` before the time-range tools |

> 🔌 **What the API gave us:** Nexus Dashboard didn't just have an API: it
> exposes MCP itself, with API-key authentication and role-based access. For
> a platform that's already automated through its API, adding MCP was an
> extension of that work, not a rewrite.

> 🔒 **Lab only:** `ND_VERIFY_TLS=false` skips certificate checks because the
> pod uses a self-signed certificate. In production, use a certificate from
> your own CA and turn verification on.

**Next:** Lab 05 — one question across all three domains.
