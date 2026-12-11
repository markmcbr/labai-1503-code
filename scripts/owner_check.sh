# Sourced by lab.sh and scripts/ui.sh, from the lab folder. Stops early, with the fix, when the
# lab folder would end up owned by root: running with sudo, or a folder Docker created by itself.
if [ "$(id -u)" = "0" ]; then
  echo "Run this as the lab user, not with sudo or as root."
  echo "Everything it writes (.env, logs/, .venv) would belong to root, and the lab user could not change it."
  exit 1
fi
if [ ! -O . ] || { [ -d logs ] && [ ! -w logs ]; } || { [ -e .env ] && [ ! -w .env ]; }; then
  echo "Some of this folder belongs to another user, so the lab cannot save its settings:"
  echo "    $(pwd)"
  echo "This happens when Docker creates the folder itself, or when a command was run with sudo."
  echo "To fix it, run this once (it asks for the password), then try again:"
  echo "    sudo chown -R $(id -un):$(id -gn) $(pwd)"
  exit 1
fi
