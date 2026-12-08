# Lab plan (instructor notes)

**Story:** "See it, understand it, change it safely, connect it." Each lab adds
one idea, and Lab 05 is the payoff: one plain-English question answered with
data from all three domains.

**Pod per attendee:** Windows jump host (VS Code, Python), ACI simulator,
virtual Nexus Dashboard 4.3.1 with a CML NX-OS fabric onboarded and a per-pod
ND API key, shared read-only Intersight key, Gemini 3.1 Flash Lite via the
chat-ai gateway (`LLM_BASE_URL`). The agent trades the client id/secret in
`.env` for a one-hour token and refreshes it itself.

**Before attendees arrive:** run `.\lab.cmd preflight` on each pod. It checks
the token, model, Intersight, ACI and Nexus Dashboard in about a minute.

## Timing (about 62 min)

| # | Lab | Min | Key prompt(s) | Callout for the room |
|---|-----|-----|---------------|----------------------|
| 00 | Setup | 5 | `check_lab.py` | Pre-staged: repo cloned, `.env` filled. Attendees only run the check. |
| 01 | Meet MCP (Intersight) | 10 | "What alarms are active?" | The model sees tool *descriptions*, not code. Read-only key = least privilege. |
| 02 | Monitor ACI | 7 | "How healthy is the fabric? Summarize the top 3 faults and what to do." | The agent turns 200 faults into 3 actions. |
| 03 | Configure ACI | 10 | "Build a 3-tier app tenant called `shop`: web, app, db, gateway 10.10.10.1/24." then "Allow https from web to app with a contract." | First a one-shot shortcut tool, then the agent chains granular tools (filter → contract → provider/consumer) with an approval per change. Verify in APIC GUI; try to delete `common` and watch the code-level block. |
| 04 | ND built-in MCP | 7 | "Summarize the health of each ND fabric and the top anomalies from the last 2 hours." then "Explain the root cause of the worst one." | No code to write: ND 4.3.1 ships its own MCP server. Look at `servers.json`: a URL and an API key instead of a script. The key's user RBAC applies; the server is GET-only. |
| 05 | Cross-domain | 10 | "Server `<name>` has an alarm. Where does it connect in ACI, and is the fabric healthy there and in ND?" | The agent chains Intersight → ACI → ND without being told the steps. |
| 06 | Build a dashboard | 10 | "Create an environment health report covering health, inventory and topology." then "Delete the legacy tenant, then refresh the dashboard." | Code collects the facts and builds the tables and KPI cards; the model writes only the summary (yellow AI-written boxes). Fact-check one number. Refresh shows the cards move, with no model involved. Attendees leave with a dashboard of their own pod. |
| 07 | Wrap | 3 | Open `logs/audit.jsonl` | Every action is traceable, including the report. What production adds: RBAC, change tickets, rate limits. |

**Client:** every lab uses the agent in the VS Code terminal
(`python agent\main.py`), talking to the internal model. VS Code's built-in
agent mode isn't used: it can't use the gateway's token flow, and one client
keeps every pod behaving the same.

**Stretch (fast finishers):** set `ACI_DRY_RUN=true` in `.env`, ask the agent
for a change, and approve it. The tool returns the exact JSON it *would* send
and APIC is untouched. Point: guardrails live in code, not in the prompt.
Set it back to `false` afterwards.

## Pod staging (before attendees arrive)

1. Start the ACI simulator and run the bootstrap on the pod's jump host:
   `.\lab.cmd` → 4 ACI fabric → 3 (or `python scripts/bootstrap_aci_fabric.py`). Switches are discovered in waves, so this takes
   several minutes. Lab 02 faults, Lab 05 endpoints and the Lab 06 topology
   all need registered switches.
2. Seed the content the labs need: `.\lab.cmd` → 4 ACI fabric → 5 (Lab 02
   faults: tenant `legacy`) and → 6 (Lab 05 endpoints: the server's vNIC MACs
   as static endpoints in tenant `prod`). Or run
   `python scripts/seed_aci_faults.py` and
   `python scripts/seed_aci_endpoints.py --server <name>`. Option 7 removes
   both tenants again.
3. Run `.\lab.cmd preflight` (about a minute): token, model, Intersight, ACI,
   Nexus Dashboard. Fix anything it marks FAIL.
4. Run `.\lab.cmd full` (or menu option 1): every test, with a results file
   in `logs\test-runs\` per pod.

**Optional opening demo (instructor):** on a spare, unbootstrapped pod, ask
the agent "Discover and register my ACI fabric. Use leaf-101+ and
spine-201+." It reads `aci_get_fabric_membership`, registers each pending
switch with `aci_register_node` (one approval per switch), and checks again
for the next wave. Because of the waits between waves, record it in advance
or start it before the session.

## Build to-dos

- [ ] Confirm tool calling works on the gateway with `scripts/test_llm_toolcall.py` (Test 2)
- [ ] Create an ND API key per pod (user menu → Manage API keys) for a
      read-only user, and put it in each pod's `.env`
- [ ] Confirm the agent reaches `https://<nd>/api/v1/mcp` from the jump host
      (`check_lab.py` lists the tool count). Lab uses `ND_VERIFY_TLS=false`;
      call out that production should use a CA-signed ND cert instead
- [ ] Make sure the CML fabric has anomalies in the last 2 hours at lab time
      (ND's anomaly tool defaults to a 2-hour window); stage a link flap if not
- [ ] **Token:** run `.\lab.cmd token --refresh` on a pod with the real client
      id/secret. It should fetch a token (about 3600s) and survive a forced
      refresh. The chat call sends the token in the `api-key` header (`LLM_TOKEN_HEADER`) and
      the app key in the `user` field; confirm `scripts/test_llm_toolcall.py`
      passes, and set `LLM_TOKEN_SCOPE` if the gateway needs a scope
- [ ] **Lab 05 seed script:** `scripts/seed_aci_endpoints.py` is written and
      tested against a fake APIC only. Run it on a real simulator
      (`--dry-run` first) and confirm `aci_find_endpoint` finds the MACs. If
      APIC raises faults for the static endpoints, they may need a physical
      domain on the EPG; adjust `tenant_body()`
- [ ] **Lab 02 seed:** `scripts/seed_aci_faults.py` is written and tested
      against a fake APIC only. Run it on a real simulator and confirm it
      lists at least three faults. Fault codes and wording come from APIC, so
      check that the Lab 02 prompts still read right
- [ ] Pick the Intersight server name for Lab 05 and put it in the guide
      (replace `<SERVER_NAME>` in `labs/05-cross-domain.md`)
- [ ] If you set `ACI_WRITE_TENANT_PREFIX` (below), change the tenant names in
      Lab 03 (`shop`) and the seeded tenants to start with it
- [ ] Decide if ACI sim should also be onboarded to ND: then
      `get_nd_security_segmentation` shows tenants/EPGs, and Lab 03's new
      tenant appears in ND too — a nice cross-check
- [ ] **Lab 06:** run test plan Step 9 on a pod; confirm the PDF comes out
      through Edge, and whether ND's topology draws as a diagram or falls back
      to a table (its output format isn't documented — send a sample to tune)
- [ ] **Lab 06:** decide if attendees should take the report with them
      (email/USB/share), and set `REPORT_AUTO_OPEN=true` if you'd rather it
      opens by itself
- [ ] **ACI write tools:** the agent now sees ~40 tools with everything
      loaded. Re-run the Lab 05 cross-domain question and confirm Flash Lite
      still picks the right ones. If it struggles, set `ACI_WRITE_MODE=off`
      for the read-only labs, or move to a larger deployment
- [ ] Decide whether attendees' pods should use `ACI_WRITE_TENANT_PREFIX`
      (e.g. `lab-`), so writes can only land in lab tenants
- [ ] Run `bootstrap_aci_fabric.py` on a fresh simulator and time it; confirm
      the `dhcpClient` fields it reads (serial, nodeRole, nodeId) match the
      simulator. If anything is skipped, send Claude the output of
      `python scripts\mcp_probe.py aci aci_query "path=/api/class/dhcpClient.json"`
- [ ] Screenshots for each lab into `labs/images/`
- [ ] Dry run end-to-end on one pod and time each lab
- [ ] Tag a release (`v1.0-event`) as the known-good state
