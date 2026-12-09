# Lab 00 — Setup and lab check (5 min)

Your pod is already prepared: the repo is cloned to `C:\Users\demouser\labai-1503-code`
and `.env` holds your pod's addresses and credentials. You only need to
confirm everything is reachable. If the repo isn't there, clone it into
`C:\Users\demouser` (see the quick start in the README).

## Steps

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
