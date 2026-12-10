# Lab 00 — Setup and lab check (5 min)

Your pod is usually already prepared: the repo is cloned to `C:\Users\demouser\labai-1503-code`
and `.env` holds your pod's addresses and credentials. In that case go straight
to [Check the lab](#check-the-lab).

If the repo isn't there, clone it into `C:\Users\demouser` (see the quick start
in the README). If `.env` still has `CHANGE-ME` values, fill it in first.

## Fill in `.env` (only if it isn't already)

`.env` lives in the repo folder and is never committed. You don't edit it by
hand: run the wizard in the VS Code terminal.

```powershell
.\lab.cmd setup
```

It asks only for what is still `CHANGE-ME`. Secrets are hidden as you paste
them, and each one is confirmed by typing it twice. After each secret it says
how many characters it received (never the value), so you can tell a truncated
paste from a good one.

| It asks for | What to enter |
|-------------|---------------|
| **Basic credential** (`LLM_BASIC_AUTH`) | The whole value after `Basic ` in your token request (the base64 text of `client_id:client_secret`). Press Enter instead to type the client id and secret separately |
| **AI gateway app key** (`LLM_APP_KEY`) | The app key issued to you |
| **Intersight API key ID** (`INTERSIGHT_KEY_ID`) | The ID shown with your read-only Intersight API key |
| **Intersight secret key** | The wizard offers to save it for you. Paste the whole key, from `-----BEGIN` to `-----END`. It is saved as `keys\intersight.pem` in the repo folder |
| **APIC password** (`APIC_PASSWORD`) | The ACI admin password from the lab guide (Topologies, Lab logins) |
| **Nexus Dashboard API key** (`ND_API_KEY`) | In ND: user menu (top right) → **Manage API keys** → **Add API key**. Copy it straight away; ND shows it once |

Already filled in for you: the AI gateway address, token address and model name
(`LLM_BASE_URL`, `LLM_TOKEN_URL`, `LLM_DEPLOYMENT`), and the ACI and Nexus Dashboard
addresses and users (`APIC_URL`, `APIC_USER`, `ND_URL`, `ND_USER`). They are the same
in every lab session, and are listed on the guide's Topologies page. The ACI password is
the one exception: it is the same too, but you add it yourself.
Everything else in `.env` has a built-in default.

If the jump host has a credentials file (see `docs/lab-credentials.example.txt`
for its format), load it in one step. It holds only the shared AI and Intersight secrets,
and the import leaves the ND API key for you to enter. The wizard shows only the names of what it
set, never the values, then asks for whatever is still missing:

```powershell
.\lab.cmd setup --from C:\Users\demouser\lab-credentials.txt
```

To redo just one system, run `.\lab.cmd setup ai`, `.\lab.cmd setup intersight`,
`.\lab.cmd setup aci` or `.\lab.cmd setup nd` (Enter keeps each current value).
`.\lab.cmd setup --all` goes through every setting, and `code .env` edits the
file directly.

## Check the lab

1. On the jump host desktop, open **VS Code**.
2. **File → Open Folder** → `C:\Users\demouser\labai-1503-code`.
3. Open a terminal: **Terminal → New Terminal**. It opens in the repo folder
   with the Python environment active (you'll see `(.venv)` in the prompt).
4. Run the lab check:

   ```powershell
   python scripts\check_lab.py
   ```

## Expected result

```
  PASS  .env         all values set
  PASS  Intersight   12 servers visible
  PASS  ACI (APIC)   5 fabric nodes (2 spines, 2 leaves, 1 APIC)
  PASS  Nexus Dash.  built-in MCP server answered with 10 tools
  PASS  AI model     model replied: READY (token ok, 3600s)

All checks passed — you are ready for Lab 01.
```

> ✅ **Checkpoint:** five PASS lines. If any line says FAIL, raise your hand —
> don't fix `.env` yourself.
