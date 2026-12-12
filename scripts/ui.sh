#!/usr/bin/env bash
# The lab web page, in a Docker container. Normally run through the launcher:
#   ./lab.sh ui            start it (if needed) and print the address
#   ./lab.sh ui restart    start it again, to load code you just pulled (ends any open chat)
#   ./lab.sh ui stop       stop it
#   ./lab.sh ui logs       show what it printed
#   ./lab.sh ui rebuild    rebuild the image, then start it again (same as restart, plus the rebuild)
set -euo pipefail
cd "$(dirname "$0")/.."
. scripts/owner_check.sh      # refuses to run as root or in a folder owned by root

cmd="${1:-up}"
ACCESS=logs/ui-access.txt

if ! docker info >/dev/null 2>&1; then
  echo "Docker is not usable by this user."
  echo "If it says 'permission denied', add yourself to the docker group and log in again:"
  echo "    sudo usermod -aG docker \$USER"
  exit 1
fi

# The container runs as this user, so .env and logs/ keep the right owner.
export LAB_UID="$(id -u)" LAB_GID="$(id -g)"

# Where the shared credentials file is on this VM. The container gets that folder, read-only.
# Created here (as this user) if it is missing, so Docker does not create it as root.
export LAB_INFO_DIR="${LAB_INFO_DIR:-/home/cisco/lab-info}"
export LAB_INFO_FILE="${LAB_INFO_FILE:-setup-info.txt}"
mkdir -p "$LAB_INFO_DIR"

# The address to type in the browser: this VM's address on the way to the lab network.
address="$(ip -4 route get 198.18.133.200 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -n1 || true)"
[ -n "$address" ] || address="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"
export LAB_UI_ADDRESS="${address:-localhost}"

running() { [ "$(docker inspect -f '{{.State.Running}}' labai-1503-ui 2>/dev/null || true)" = "true" ]; }

# The page only reads its Python code when it starts, and the lab folder is mounted into it, so a
# git pull changes the files but not what is running. True if a .py file is newer than the container.
stale_code() {
  local started
  started="$(docker inspect -f '{{.State.StartedAt}}' labai-1503-ui 2>/dev/null || true)"
  [ -n "$started" ] && [ -n "$(find ui/app agent scripts mcp_servers -name '*.py' -newermt "$started" 2>/dev/null | head -n1 || true)" ]
}

case "$cmd" in
  up|start|rebuild|restart)
    [ -f .env ] || cp .env.example .env
    mkdir -p logs
    if [ "$cmd" = "rebuild" ]; then docker compose build; fi
    old_id="$(docker inspect -f '{{.Id}}' labai-1503-ui 2>/dev/null || true)"
    marker="$(mktemp)"        # a restarted page rewrites the address file after this moment
    trap 'rm -f "$marker"' EXIT
    # "up" does nothing if it is already running with the same settings. A new image or a changed
    # setting replaces the container, but a git pull alone does not, so restart and rebuild always do.
    recreate=""
    case "$cmd" in rebuild|restart) recreate="--force-recreate" ;; esac
    docker compose up -d $recreate
    new_id="$(docker inspect -f '{{.Id}}' labai-1503-ui 2>/dev/null || true)"
    if [ "$old_id" = "$new_id" ] && running; then
      echo "The lab page is already running."
    else
      for _ in $(seq 1 60); do
        [ -s "$ACCESS" ] && [ "$ACCESS" -nt "$marker" ] && break
        sleep 1
      done
    fi
    if [ ! -s "$ACCESS" ]; then
      echo "The page did not start. See:  ./lab.sh ui logs"
      exit 1
    fi
    echo
    if grep -q '?t=' "$ACCESS"; then
      echo "Open this link in the browser on the jump host:"
      echo
      echo "    $(cat "$ACCESS")"
      echo
      echo "The link has a code that changes every time the page starts. Run  ./lab.sh ui  to see it again."
    else
      echo "Open this address in the browser on the jump host:"
      echo
      echo "    $(cat "$ACCESS")"
    fi
    if [ "$old_id" = "$new_id" ] && stale_code; then
      echo
      echo "The page is still running the code from before your last update."
      echo "Load the new code with:  ./lab.sh ui restart   (this ends any open chat)"
    fi
    ;;
  stop|down)
    docker compose down
    rm -f "$ACCESS"
    ;;
  logs)
    docker compose logs --tail 100
    ;;
  *)
    echo "Usage: ./lab.sh ui [up|restart|stop|logs|rebuild]"
    exit 2
    ;;
esac
