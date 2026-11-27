#!/usr/bin/env bash
# Foundry Guard — One-Click Safe Launcher for macOS (Apple Silicon M1/M2/M3/M4 & Intel)
# Strictly isolated: NEVER modifies ~/.codex/config.toml, shell profiles, or launchctl env.

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PORT="${PORT:-8787}"
HOST="${HOST:-127.0.0.1}"

if [[ "${1:-}" == "--daemon" || "${1:-}" == "-d" ]]; then
  exec "${REPO_DIR}/service-ctl.sh" start --host "${HOST}" --port "${PORT}"
fi
if [[ "${1:-}" == "--install-service" ]]; then
  exec "${REPO_DIR}/service-ctl.sh" install --host "${HOST}" --port "${PORT}"
fi

echo "================================================================"
echo " Foundry Guard · macOS ($(uname -m)) Safe Launcher"
echo " Isolation Guarantee: Your real ~/.codex/config.toml is UNTOUCHED"
echo " Tip: Run './service-ctl.sh install' for background auto-start"
echo "      or  './start-mac.sh --daemon' to detach from Terminal!"
echo "================================================================"

if [[ ! -f "${REPO_DIR}/apps/web/dist/index.html" ]] || [[ -n "$(find "${REPO_DIR}/apps/web/src" -newer "${REPO_DIR}/apps/web/dist/index.html" 2>/dev/null | head -n 1)" ]]; then
  echo "[1/3] Building latest Apple-minimalist Web Console v4.0..."
  if [[ ! -d "${REPO_DIR}/apps/web/node_modules" ]]; then
    (cd "${REPO_DIR}/apps/web" && npm install --no-audit --no-fund)
  fi
  (cd "${REPO_DIR}/apps/web" && npm run build)
else
  echo "[1/3] Web Console dist is up to date."
fi

if [[ ! -x "${REPO_DIR}/.venv/bin/python" ]]; then
  echo "[2/3] Creating isolated Python virtual environment (.venv)..."
  python3 -m venv "${REPO_DIR}/.venv"
fi

if [[ ! -x "${REPO_DIR}/.venv/bin/uvicorn" ]] || ! "${REPO_DIR}/.venv/bin/python" -c "import foundry_guard" >/dev/null 2>&1; then
  echo "[2/3] Installing Foundry Guard server & fg-cli in .venv..."
  "${REPO_DIR}/.venv/bin/pip" install --quiet --no-build-isolation -e "${REPO_DIR}/apps/server[dev]" || \
    "${REPO_DIR}/.venv/bin/pip" install --quiet -e "${REPO_DIR}/apps/server[dev]"
else
  echo "[2/3] Python editable environment (.venv) is already ready — skipping slow pip network check."
fi

echo "[3/3] Starting Foundry Guard on http://127.0.0.1:${PORT} ..."
exec env FG_DB_PATH="${REPO_DIR}/.foundry-guard-data/foundry_guard_live.db" \
  "${REPO_DIR}/.venv/bin/uvicorn" foundry_guard.main:app --host 127.0.0.1 --port "${PORT}"
