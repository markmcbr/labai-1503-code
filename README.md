# AI Agents for the Data Center — MCP Hands-On Lab

Use an AI agent to monitor, troubleshoot, and configure a data center built on
**Cisco Intersight**, **ACI**, and **Nexus Dashboard**. The agent connects to
each domain through **MCP (Model Context Protocol)** servers you can read
end to end.

**Time:** 45–60 minutes · **Level:** network engineers new to AI agents · **Format:** hands-on, one dedicated pod per attendee

## How it fits together

```
 You (VS Code terminal on the Windows jump host)
   │
   ▼
 agent/main.py ── HTTPS ──► Gemini 3.1 Flash Lite  (decides which tool to call)
   │
   │  MCP (list_tools / call_tool)
   ├─ stdio ─► mcp_servers/intersight_server.py ──► Intersight API  (read-only key)   ┐ servers we
   ├─ stdio ─► mcp_servers/aci_server.py        ──► APIC simulator  (read + approved  │ built
   │                                                                  writes)          │
   ├─ stdio ─► mcp_servers/report_server.py     ──► HTML + PDF reports (reports/)     ┘
   └─ HTTPS ─► Nexus Dashboard 4.3.1 built-in MCP server  (/api/v1/mcp, API key)  ← vendor-provided
```

The lab shows both ways MCP shows up in real life: servers **you build**
around an API (Intersight, ACI) and a server **the vendor ships** inside the
product (Nexus Dashboard 4.3.1). The agent treats them the same.

The model never talks to your infrastructure directly. It can only ask for a
tool by name; the agent runs it, asks you first if it changes anything, and
logs every call to `logs/audit.jsonl`.

## Labs

| # | Lab | Time | You'll learn |
|---|-----|------|--------------|
| 00 | [Setup and lab check](labs/00-setup.md) | 5 min | Repo, `.env`, health check |
| 01 | [Meet MCP with Intersight](labs/01-meet-mcp-intersight.md) | 10 min | What a tool is, how the agent picks one |
| 02 | [Monitor ACI](labs/02-monitor-aci.md) | 7 min | Health, faults, summarising noise |
| 03 | [Configure ACI safely](labs/03-configure-aci-safely.md) | 10 min | Write tools, human approval, verify in the GUI |
| 04 | [Nexus Dashboard's built-in MCP server](labs/04-nexus-dashboard-mcp.md) | 7 min | Remote MCP, API keys, RBAC, anomalies |
| 05 | [Cross-domain troubleshooting](labs/05-cross-domain.md) | 10 min | One question, three domains |
| 06 | [Build a dashboard you can regenerate](labs/06-build-a-report.md) | 10 min | Code collects facts, the model writes the summary; HTML + PDF, refreshed on demand |
| 07 | [Wrap-up: guardrails and the audit log](labs/07-wrap-up.md) | 3 min | What production would need |

See [labs/README.md](labs/README.md) for the full plan.

## Quick start (jump host)

```powershell
cd C:\Users\demouser
git clone https://github.com/markmcbr/labai-1503-code.git
cd labai-1503-code
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
.\lab.cmd start            # the setup checklist: ACI password, fabric build, credentials, ND key, lab check
.\.venv\Scripts\python.exe agent\main.py
```

`.\lab.cmd start` is the attendee's setup. It starts the ACI fabric bootstrap in the background as soon
as the ACI password in `.env` has been tested, so the fabric builds while you add the Nexus Dashboard key
and import the shared credentials. Its logic is in `scripts/lab_setup_core.py`; `scripts/lab_start.py`
only draws the checklist.

**Web page (Linux lab VM):** `./lab.sh ui` starts the lab web page in a Docker container and prints its
address, `http://<vm-ip>:8080`. There is no login: anyone who can reach port 8080 can use the page, so it is
for a lab network that only the attendee's jump host can reach. It only answers to the VM's IP address (not to
other host names), and changes must come from the page itself. To require a random access link instead, run
`LAB_UI_ACCESS=token ./lab.sh ui`. The page has five tabs: Setup (the same checklist, with buttons and a field for each value you type by
hand), Agent (a chat that shows each tool call, with Approve and Deny buttons for changes to ACI), Reports
(the HTML reports the agent builds in `reports/`, each opened in its own browser tab; a path such as
`/app/reports/x.html` in an answer is a link too), Status (the ACI fabric build and the lab check) and Audit
(`logs/audit.jsonl`). It needs Docker and your user in the
`docker` group. The code is in `ui/app` and the agent loop it shares with the terminal is `agent/core.py`.
`./lab.sh ui stop` stops it, `./lab.sh ui logs` shows its output, and `./lab.sh ui rebuild` rebuilds the
image. After a `git pull`, run `./lab.sh ui restart` (or `rebuild`): the page reads its Python code only
when it starts, so a pull alone changes the files but not what is running (`./lab.sh ui` says so when
that is the case). The container has no browser, so Lab 06 reports are made as HTML only (no PDF). Use the terminal
checklist or the web page for one setup, not both.

**Instructors:** after setup, run every test from one menu, with nothing to type:

```powershell
.\lab.cmd start       # the attendee setup checklist
.\lab.cmd             # the test menu
.\lab.cmd preflight   # about a minute: token, model, Intersight, ACI, Nexus Dashboard
.\lab.cmd full        # run the whole test plan unattended; results saved in logs\test-runs\
.\lab.cmd token       # just get the AI token (add --refresh to test a refresh)
.\lab.cmd setup    # fill in .env by answering questions (--all to review every setting)
.\lab.cmd setup nd # just one system: ai, intersight, aci or nd
```

The menu runs the same checks as [docs/connection-test-plan.md](docs/connection-test-plan.md).

## Repo layout

```
agent/          main.py (terminal chat), core.py (the agent loop as an event stream), llm.py (model adapter),
                llm_auth.py (gateway token), servers.json
mcp_servers/    intersight_server.py, aci_server.py, report_server.py  (ND's server runs on ND itself)
labs/           step-by-step guides (+ images/ for screenshots)
lab.cmd         test menu launcher (scripts/lab_menu.py)
lab.sh          Linux launcher (start, ui, the test menu); docker-compose.yml runs the web page
ui/             the lab web page (./lab.sh ui): Dockerfile, requirements.txt, app/ (FastAPI server + static page)
scripts/        setup.ps1, setup.sh, ui.sh, check_lab.py, mcp_probe.py, test_token.py, test_llm_toolcall.py,
                bootstrap_aci_fabric.py, test_aci_writes.py, test_report.py, lab_menu.py, env_setup.py,
                lab_start.py + lab_setup_core.py (the attendee setup checklist, shared by the terminal and the web page)
docs/           connection-test-plan.md (instructor pre-flight)
.vscode/        editor settings (mcp.json is not used by the labs: they run the agent in the terminal)
tests/          test_llm_auth.py: offline check of the token handling (no accounts needed)
                test_lab_setup.py: offline checks of the setup checklist
                test_agent_core.py: offline checks of the agent event stream and the terminal chat
                test_ui_app.py: offline checks of the web page (access, setup routes, chat, approvals)
                test_bootstrap.py: offline checks of the ACI fabric bootstrap (a scripted fake APIC)
logs/           audit.jsonl, bootstrap-status.json, bootstrap.log, setup-state.json (created at runtime, git-ignored)
reports/        generated reports + .snapshots/ (created at runtime, git-ignored)
```
