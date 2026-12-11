#!/usr/bin/env bash
# Lab launcher on Linux. Run from the repo root, the same way as lab.cmd on Windows:
#   ./lab.sh start      the attendee setup checklist (in the terminal)
#   ./lab.sh ui         the lab web page: setup, agent chat, status, audit (needs Docker)
#   ./lab.sh            the test menu (troubleshooting)
#   ./lab.sh setup ...  fill in .env, e.g.  ./lab.sh setup aci
cd "$(dirname "$0")"
. scripts/owner_check.sh                  # refuses to run as root or in a folder owned by root
if [ "${1:-}" = "ui" ]; then               # the web page runs in Docker and needs no Python setup
  shift
  exec bash scripts/ui.sh "$@"
fi
if [ ! -x .venv/bin/python ]; then
  echo "Setup has not run yet. Run:  bash scripts/setup.sh"
  exit 1
fi
exec .venv/bin/python scripts/lab_menu.py "$@"
