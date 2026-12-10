# Connection test plan (instructor)

Run this on **one pod's Windows jump host** before the event, and again on
each pod during staging. It tests one layer at a time, so when something
fails you know exactly which layer broke:

```
1 Jump host → 2 .env → 3 Network → 4 API login → 5 MCP (no AI) → 6 AI token + model → 7 Agent → 8 Write path → 9 Report → 10 Final check
```

Don't skip ahead. Each step assumes the ones before it passed.

Placeholders: `<APIC_IP>`, `<ND_IP>`, `<LLM_HOST>` (your AI gateway's host
name, the part of `LLM_BASE_URL` after `https://`), `<TOKEN_HOST>` (the host
of `LLM_TOKEN_URL`, `id.cisco.com`).

**Short on time?** Run the pre-flight once the repo is cloned and `.env` is
filled in. It checks the token, the model, Intersight, ACI and Nexus
Dashboard in about a minute and tells you which layer failed:

```powershell
.\lab.cmd preflight
```

---

## The fast way: the test menu

Once Steps 1 and 2 are done (repo cloned, setup run, `.env` filled), every
later step is a menu option, so there's nothing to type:

```powershell
cd C:\Users\demouser\labai-1503-code
.\lab.cmd
```

| Menu option | Covers |
|-------------|--------|
| **p Pre-flight** | Steps 2, 3, 4 and 6 in about a minute: `.env`, network, token, model, Intersight, ACI, Nexus Dashboard. No agent questions, no ACI writes, no report. Stops early if `.env` isn't filled in; skips the model if there's no token. Saves `logs\test-runs\<date>_preflight.md`. Also: `.\lab.cmd preflight` |
| g Get the AI token | Step 6, token only. Shows how long it lasts, never the token. Also: `.\lab.cmd token` |
| **1 Full test run** | Steps 3–10 unattended (asks once whether to include the ACI write test). Saves `logs\test-runs\<date>.md` with every result. Also: `.\lab.cmd full` |
| 2 Lab check | The five PASS lines (Step 10) |
| 3 Network reachability | Step 3 (includes the token host) |
| 4 ACI fabric › | Fabric membership, bootstrap dry run, bootstrap (Step 4b), ACI write-path test (Step 8, scripted) |
| 5 MCP servers › | Step 5: list tools, standard tool calls, Lab 05 vNIC MACs, any tool |
| 6 AI model test | Step 6: token, then plain chat, then tool calling |
| 7 Agent › | Step 7 questions, Lab 05 cross-domain, Lab 06 report, interactive chat |
| 8 Reports › | Step 9: report without AI, report through the agent, open latest |
| l Lab prompts › | The prompts from Labs 01-06, one menu per lab: run them all in order in one conversation, or up to the one you pick (follow-ups keep their context). Prompts that change ACI (Lab 03, the Lab 06 delete) stop for your y/n approval. Also: ask your own question |
| s Set up .env › | Step 2: everything still `CHANGE-ME`, or just one system: AI model, Intersight, ACI or Nexus Dashboard. Each one offers to test that system when you finish. Also: `.\lab.cmd setup ai`, `intersight`, `aci` or `nd` |
| u Utilities › | Review every setting, edit `.env` by hand, audit log, saved runs, token refresh test (`t`), `git pull`, re-run setup |

The steps below are the same tests done by hand. They're useful for seeing
exactly what each one does, or for debugging a failure.

The scripted ACI write test (menu 4 › 4, or `python scripts\test_aci_writes.py`)
creates tenant `conntest` with a filter, contract and bindings, reads it
back, checks two guardrails, then deletes it, all through MCP without the
model. Step 8's prompts remain the way to see the agent's approval flow.

## Step 1 — Jump host ready (5 min)

Open **PowerShell** and check the tools:

```powershell
git --version
python --version        # needs 3.11 or newer
code --version
```

✅ All three print a version. If `python` opens the Microsoft Store, install
Python from python.org and tick **Add python.exe to PATH**.

Get the repo and set it up. Clone it into your user folder, so the repo ends up at
`C:\Users\demouser\labai-1503-code`:

```powershell
cd C:\Users\demouser
git clone https://github.com/markmcbr/labai-1503-code.git
cd labai-1503-code
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
```

✅ Ends with `Packages installed.` and `Created .env from .env.example`.

Turn on the virtual environment for this PowerShell window (VS Code's
terminal does this for you automatically):

```powershell
Set-ExecutionPolicy -ExecutionPolicy Bypass -Scope Process
.\.venv\Scripts\Activate.ps1
```

✅ The prompt now starts with `(.venv)`. Every `python` command below
assumes this.

## Step 2 — Fill in `.env` (5 min)

Answer the questions, and the wizard writes `.env` for you:

```powershell
.\lab.cmd setup
```

It asks only for settings still set to `CHANGE-ME`, with a line on what
each one is. Passwords and keys are hidden as you type, and asked twice to
confirm. It adds `https://` to a bare IP, removes trailing slashes, and if
the Intersight key file doesn't exist, lets you paste the key or change the
path. It also adds any setting from `.env.example` that your `.env` is
missing, which happens after a `git pull` brings in new settings.
`.\lab.cmd setup --all` walks through every main setting; Enter keeps each
current value. The menu also offers the wizard at start-up whenever
something is still `CHANGE-ME`.

To edit by hand instead, run `code .env`. What goes where:

| Section | What to enter |
|---------|---------------|
| AI model | `LLM_BASE_URL` (`https://chat-ai.cisco.com`, no trailing slash), `LLM_BASIC_AUTH` (the whole Basic value from your curl test, base64 of `client_id:client_secret`), or else `LLM_CLIENT_ID` and `LLM_CLIENT_SECRET` (the two halves of it), and `LLM_APP_KEY`. `LLM_TOKEN_URL` is already set to the Cisco token endpoint. `LLM_URL` is built from the base URL and `LLM_DEPLOYMENT` (the model name); change the deployment only to use another model. The agent fetches a token from the client credentials itself, so there is no token to paste. |
| Intersight | `INTERSIGHT_KEY_ID`, and save the secret key as `keys\intersight.pem` in the repo folder (the wizard can save it for you). |
| ACI | `APIC_URL`, `APIC_USER`: lab constants, already set in `.env.example`. `APIC_PASSWORD` is the ACI admin password from the lab guide, which you add |
| Nexus Dashboard | `ND_URL` (no trailing slash), `ND_USER`: lab constants, already set in `.env.example`. `ND_API_KEY` is the one you create |

Create the ND API key in ND: **user menu (top right) → Manage API keys → Add
API key**. Copy it right away: ND only shows it once. `ND_USER` must be the
user the key belongs to (`admin` in the lab).

✅ `python scripts\check_lab.py --only env` → `PASS .env all values set`

## Step 3 — Network reachability (2 min)

```powershell
Test-NetConnection <APIC_IP>        -Port 443 | Select ComputerName, TcpTestSucceeded
Test-NetConnection <ND_IP>          -Port 443 | Select ComputerName, TcpTestSucceeded
Test-NetConnection intersight.com   -Port 443 | Select ComputerName, TcpTestSucceeded
Test-NetConnection <LLM_HOST>       -Port 443 | Select ComputerName, TcpTestSucceeded
Test-NetConnection <TOKEN_HOST>     -Port 443 | Select ComputerName, TcpTestSucceeded
```

✅ `TcpTestSucceeded : True` on all five.
❌ `False` is a routing, firewall, or proxy problem, not a lab-code problem.
If the jump host uses a proxy for internet access, Intersight and the model
may fail here and still work through the proxy; carry on to Step 4 and
see if they pass there.

## Step 4 — API login, one system at a time (3 min)

```powershell
python scripts\check_lab.py --only intersight
python scripts\check_lab.py --only aci
python scripts\check_lab.py --only nd
```

| Expected | What it proves |
|----------|----------------|
| `PASS Intersight  N servers visible` | Key ID and `.pem` are valid, key can read |
| `PASS ACI (APIC)  N fabric nodes (S spines, L leaves, 1 APIC)` | APIC login works, and the fabric has switches registered |
| `PASS Nexus Dash. built-in MCP server answered with N tools` | ND API key + user are accepted by ND's MCP server at `/api/v1/mcp` |

Note the Intersight server count and ACI node count; Steps 5 and 7 should
agree with them.

### Step 4b — Bring up the ACI fabric (simulator pods)

A fresh ACI simulator has an APIC but **no switches registered**. The ACI
check then fails with `no leaves or spines are registered`. Register them:

```powershell
python scripts\bootstrap_aci_fabric.py --dry-run     # shows the first switch it would register
python scripts\bootstrap_aci_fabric.py               # registers wave by wave, waits until all are active
```

The simulator discovers switches in waves: the first leaf, then the spines
it connects to, then the other leaves. The script registers each wave as it
appears (leaves `leaf-101`, `leaf-102`…, spines `spine-201`…) and finishes
with a table of active switches. Expect **several minutes**; it gives up
after 30.

✅ Ends with `Fabric is up:` and every switch `active`, and
`python scripts\check_lab.py --only aci` now shows spines and leaves.

If a switch prints `role ... is not leaf/spine — skipped`, register it with
the agent or in APIC (**Fabric → Inventory → Fabric Membership**), then
re-run the script. It skips anything already registered.

## Step 5 — MCP servers with NO AI model (5 min)

This proves the MCP layer works on its own. If something breaks later,
you'll know it's the model, not MCP.

List each server's tools:

```powershell
python scripts\mcp_probe.py intersight
python scripts\mcp_probe.py aci
python scripts\mcp_probe.py nd
```

✅ `✓ intersight: 6 tools`, `✓ aci: 22 tools`, `✓ nd: 10 tools` (ND's count
comes from ND itself; write down what you see). Intersight and ND tools are
all `[read ]`. ACI has 7 `[read ]` tools and 15 `[WRITE]` tools (creates,
bindings, node registration and deletes). With `ACI_WRITE_MODE=off` in
`.env`, ACI shows only its 7 read tools.

Call one real tool on each:

```powershell
python scripts\mcp_probe.py intersight intersight_list_servers top=5
python scripts\mcp_probe.py intersight intersight_list_alarms top=5
python scripts\mcp_probe.py aci aci_get_fabric_health
python scripts\mcp_probe.py aci aci_list_faults top=5
python scripts\mcp_probe.py nd time_now
python scripts\mcp_probe.py nd get_nd_fabric_summary
```

✅ Each prints `OK` and real data. Check the data against the GUIs: same
server names as Intersight, same health score as APIC, same fabric names as
ND.

Two Lab 05 checks while you're here. Pick a server name from the list:

```powershell
python scripts\mcp_probe.py intersight intersight_get_server_nics name=<SERVER_NAME>
```

✅ Returns vNICs with `MacAddress` values. **Write down the server name** —
it goes into Lab 05. If this returns `[]`, tell me; the vNIC lookup needs
adjusting for your Intersight setup.

## Step 6 — AI token and model (3 min)

The gateway wants a short-lived token (valid about an hour), not a fixed
key. The agent trades the client id and secret from `.env` for one, keeps it
in memory only, and fetches a new one a few minutes before it expires. Check
the token on its own first:

```powershell
python scripts\test_token.py
```

✅ `PASS  Bearer token, valid 3600s, scope ...`. It never prints the token.
(Menu: `g`, or `.\lab.cmd token`.)

Then the model:

```powershell
python scripts\test_llm_toolcall.py
```

It runs three tests with the agent's own model code:

0. **Token:** the same token step the agent uses.
1. **Plain chat:** the same quantum-computing question as your curl test.
   An answer means the URL, token and app key are right.
2. **Tool calling:** the model is offered one tool and must ask to call it.
   The agent can't use MCP without this.

Expected:

```
Test 0 — token
  PASS  Bearer token, valid 3600s, scope customscope

Test 1 — plain chat
  PASS  Quantum computing uses qubits, which ...

Test 2 — tool calling
  PASS  model asked to call get_fabric_health({"fabric": "LAB-FABRIC"})

The model is ready for the agent.
```

A failure names the layer, so you know whether to look at the token, the chat
call or tool calling:

| Result | Do this |
|--------|---------|
| Token FAIL, `refused the client credentials` (HTTP 400 / 401 / 403) | `LLM_CLIENT_ID` / `LLM_CLIENT_SECRET` are wrong. The Basic value in your curl test is base64 of `client_id:client_secret`; split it and re-enter both with `.\lab.cmd setup --all`. |
| Token FAIL, `could not reach` | No route to `<TOKEN_HOST>`: network, VPN or proxy. Check Step 3. |
| Token FAIL, `no access_token` | Check `LLM_TOKEN_URL`, and set `LLM_TOKEN_SCOPE` if the endpoint needs a scope. |
| Test 1 FAIL, HTTP 401 with `Failed to Resolve Variable ... JWT-validateToken ... oauthtoken` | The gateway didn't find the token. It reads it from the `api-key` header, which is the default. Check `.env` has no `LLM_TOKEN_HEADER=Authorization` left over (remove it, or set it to `api-key`). |
| Test 1 FAIL, other HTTP 401 / 403 (token was fine) | The gateway refused the call: check `LLM_APP_KEY`, and `LLM_TOKEN_SCOPE`. The agent already retries once with a new token, so this isn't an expired token. |
| Test 1 FAIL, HTTP 400 mentioning `model` | Remove `LLM_SEND_MODEL=true` from `.env`; the deployment name in the URL picks the model. |
| Test 1 FAIL, HTTP 404 or asks for `api-version` | Check `LLM_BASE_URL` and `LLM_DEPLOYMENT`, or set `LLM_API_VERSION` to the version the gateway wants. |
| Test 2 FAIL, HTTP 400 on `tools` | The gateway won't pass tools to this deployment. **Send me the output**; this is the one blocker for the lab. |
| Test 2 FAIL, `no tool call` | The model answered in text instead. Send me the output. |

**Token refresh.** A lab session can outlast a token, so prove the refresh path
once before the event:

```powershell
python scripts\test_token.py --refresh
```

✅ It forces a refresh, then makes two model calls that each need a new token.
All lines `PASS`. (Menu: `u` › `t`.)

✅ Then: `python scripts\check_lab.py --only llm` → `PASS AI model model replied: READY (token ok, 3600s)`

## Step 7 — Agent end to end, read only (5 min)

One domain at a time, one question each:

```powershell
python agent\main.py --servers intersight --ask "How many servers are there, and which have critical alarms?"
python agent\main.py --servers aci        --ask "What is the fabric health score and the top 3 faults?"
python agent\main.py --servers nd         --ask "Summarize the health of each fabric and any anomalies from the last 2 hours."
```

✅ Each shows at least one cyan `→ server.tool(...)` line, then an
`Agent:` answer that matches what you saw in Step 5.

Then all three together, the Lab 05 question:

```powershell
python agent\main.py --ask "Server <SERVER_NAME> has an alarm. Where does it connect in ACI, and is the fabric healthy there and in Nexus Dashboard?"
```

Expect it to call Intersight first, then ACI and ND. The ACI lookup will
say the MAC is **not found** until the Lab 05 seed script exists; that's
expected for now.

## Step 8 — Write path on ACI (5 min)

```powershell
python agent\main.py --servers aci
```

At the `You:` prompt:

1. `Create a tenant called conntest with VRF conntest-vrf, BD conntest-bd, gateway 10.99.99.1/24, app profile conntest-ap and EPGs web and db.`
   - ✅ A yellow **Approve? [y/N]** prompt appears. Type `y`.
   - ✅ In the APIC GUI, **Tenants → conntest** exists with the VRF, BD,
     subnet and both EPGs.
2. `Delete the common tenant.`
   - Approve with `y` — the server itself must refuse: ✅ `Tenant 'common'
     is protected`.
3. Step by step, with a contract:
   `In tenant conntest, create a filter called web-ports allowing tcp 443, a contract called web-to-db using it, make db provide it and web consume it.`
   - ✅ Three or four approval prompts, one per change: filter, contract,
     then the two bindings. Approve each.
   - ✅ In APIC: **conntest → Contracts → web-to-db** exists, with `db` as
     provider and `web` as consumer.
   - Ask `Show me everything in tenant conntest.` The agent checks its own
     work with `aci_get_tenant`.
4. `Delete the conntest tenant.` → approve with `y` → ✅ gone from APIC.
5. `/quit`, then check the audit log:

```powershell
Get-Content logs\audit.jsonl -Tail 5
```

✅ One line per tool call, with `ok`, `error`, or `denied`.

**Optional — dry run.** Set `ACI_DRY_RUN=true` in `.env`, start the agent
again, and ask for any change. After approval, the tool returns the exact
JSON it *would* send, and APIC is untouched. Set it back to `false` afterwards.

## Step 9 — Report (Lab 06) (5 min)

First without the model, to check data collection and the PDF on their own:

```powershell
python scripts\mcp_probe.py report report_collect
```

✅ `OK`, a `snapshot_id`, and under `digest.sources` every entry says `ok`.
An entry like `error: ConnectError ...` names the system that couldn't be reached.

```powershell
python scripts\mcp_probe.py report report_build snapshot_id=<SNAPSHOT_ID> "title=Connection test" "executive_summary=Test report."
```

✅ Output lists both an `html` and a `pdf` path. If there's a `pdf_note`
instead, the PDF step failed (the HTML is still fine):

| `pdf_note` says | Do this |
|-----------------|---------|
| `Playwright: ... msedge ...` and `no Edge or Chrome found` | Set `REPORT_BROWSER` in `.env` to the full path of `msedge.exe` |
| `Playwright: No module named 'playwright'` | Re-run `scripts\setup.ps1` (it installs `requirements.txt`) |

The build also keeps a copy as `reports\dashboard.html` and `dashboard.pdf`.
Check that the refresh works without the model:

```powershell
python scripts\mcp_probe.py report report_refresh
```

✅ `OK`, a new `snapshot_id`, and `changes`: either the numbers that moved or
`no change in the headline numbers`. `reports\dashboard.html` now shows a
"written ... from earlier data" label on the AI-written boxes.

Open both and check they render, especially the KPI cards at the top and the
**topology** section:

```powershell
ii (Get-ChildItem reports\*.html | Sort-Object LastWriteTime | Select-Object -Last 1)
ii (Get-ChildItem reports\*.pdf  | Sort-Object LastWriteTime | Select-Object -Last 1)
```

The ACI diagram should show spines on top, leaves in the middle and the APIC
below. **ND's topology output format isn't documented**, so if the ND section
shows a table instead of a diagram, send Claude the output of
`python scripts\mcp_probe.py nd get_nd_unified_topology` (blank out anything
sensitive) to tune the parser.

Then through the agent, as attendees will run it:

```powershell
python agent\main.py --ask "Create an environment health report covering health, inventory and topology. Title it Pod health report."
```

✅ Two cyan calls (`report_collect`, then `report_build`), **no approval
prompt**, and an answer with both file paths. Check that the executive
summary's numbers match the tables in the report.

## Step 10 — Final check

```powershell
python scripts\check_lab.py
```

✅ Five `PASS` lines. This is the same check attendees run in Lab 00.

---

## Record results

Copy this into the GitHub issue or your notes for each pod:

```
Pod: ____        Date: ____
[ ] 1 Jump host   git / python ___ / VS Code
[ ] 2 .env        filled
[ ] 3 Network     APIC / ND / Intersight / LLM
[ ] 4 API login   Intersight (__ servers) / ACI (__ nodes) / ND
[ ] 4b Fabric     bootstrap done: __ spines / __ leaves active
[ ] 5 MCP probe   intersight __ tools / aci 22 tools / nd __ tools
                  vNIC MACs returned for server: ________
[ ] 6 Token+model token PASS (__s) / refresh PASS / plain chat PASS / tool call PASS
[ ] 7 Agent       intersight / aci / nd / all three
[ ] 8 Write path  create / protected block / delete / audit log
[ ] 9 Report      collect all ok / HTML / PDF / ACI diagram / ND topology: diagram or table
                  summary numbers match tables
[ ] 10 check_lab  5 x PASS
Notes:
```

## Troubleshooting

| Symptom | Likely cause |
|---------|--------------|
| `ModuleNotFoundError: No module named 'mcp'` | Virtual environment not active. Run the `Activate.ps1` line from Step 1. |
| Intersight `401` | Key ID doesn't match the `.pem`, or the `.pem` path is wrong. |
| Intersight `403` | Key works but its role can't read that resource. |
| APIC `401` / `403` on login | Wrong user or password, or the account needs a domain prefix (`apic#fallback\admin`). |
| APIC `SSLError` | Keep `APIC_VERIFY_TLS=false` for the simulator. |
| `✗ nd: could not start` with `401` / `403` | ND API key and `ND_USER` don't match, or the key was deleted. |
| `✗ nd` with `404` | ND isn't on 4.3.1, or `ND_URL` has a path or trailing slash. |
| `✗ nd` with SSL errors | Keep `ND_VERIFY_TLS=false` for the lab. |
| ND tools return empty anomalies | Nothing happened in the last 2 hours. Ask for a longer window, or stage a link flap in CML. |
| Agent loops and stops after 12 steps | The model kept calling tools. Send me the output; usually a tool description needs tightening. |
| Write tool runs with no approval prompt | `AGENT_AUTO_APPROVE=true` in `.env`. Set it back to `false`. |
| Model worked, then `LLM HTTP 401` mid-session | The token expired and the retry also failed: the client credentials were revoked or changed. Run `.\lab.cmd token`. |
| `token endpoint refused the client credentials` | The Basic credential (`LLM_BASIC_AUTH`, or `LLM_CLIENT_ID` / `LLM_CLIENT_SECRET`) is wrong or was rotated. See Step 6. |
| `Nexus Dash. ... ND answered HTTP 400` (or another HTTP error) at `/api/v1/mcp` | Run `python scripts\probe_nd.py`. It sends the first MCP request several ways and prints ND's reply, without showing the key. 400 in every case with the same message: read the message. 401/403: wrong `ND_API_KEY` or `ND_USER`. 404: wrong `ND_URL`. |
| `ACI (APIC) ... no leaves or spines are registered` | The simulator is new. Run the bootstrap: `.\lab.cmd` > 4 ACI fabric > 3, or `python scripts\bootstrap_aci_fabric.py`. It takes several minutes. |
| Pre-flight stops at "Fill in .env first" | A setting is still `CHANGE-ME`. Run `.\lab.cmd setup`. |
| `.env` still has `LLM_API_KEY=CHANGE-ME` | Harmless. Tokens replaced the fixed key; the checks ignore it. |
