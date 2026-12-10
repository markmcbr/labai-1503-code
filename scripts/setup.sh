#!/usr/bin/env bash
# setup.sh - one-time setup on a Linux lab host. Run from the repo root:
#   bash scripts/setup.sh
# The Windows jump host uses scripts\setup.ps1; this does the same steps.
set -euo pipefail
cd "$(dirname "$0")/.."

echo "== AI DC Agent Lab setup =="

# 1. Python
PY="${PYTHON:-python3}"
if ! command -v "$PY" >/dev/null 2>&1; then
  echo "Python 3.11+ is not on PATH. Install it (on Ubuntu: sudo apt install python3 python3-venv), then re-run."
  exit 1
fi
"$PY" --version

# 2. Virtual environment and packages
if [ ! -d .venv ]; then
  "$PY" -m venv .venv || { echo "Could not create .venv. On Ubuntu: sudo apt install python3-venv"; exit 1; }
fi
.venv/bin/python -m pip install --upgrade pip --quiet
.venv/bin/python -m pip install -r requirements.txt --quiet
echo "Packages installed."

# 3. .env
if [ ! -f .env ]; then
  cp .env.example .env
  echo "Created .env from .env.example. Fill it in with:  ./lab.sh setup"
else
  echo ".env already exists - leaving it alone."
fi

mkdir -p logs
echo
echo "Next: ./lab.sh start   (the setup checklist)  or  ./lab.sh   (the test menu)"
