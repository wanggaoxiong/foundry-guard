#!/usr/bin/env bash
# Foundry Guard — One-Click Safe Launcher for macOS (Apple Silicon M1/M2/M3/M4 & Intel)
# Strictly isolated: NEVER modifies ~/.codex/config.toml, shell profiles, or launchctl env.

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PORT="${PORT:-8787}"

echo "================================================================"
echo " Foundry Guard · macOS ($(uname -m)) Safe Test Launcher"
echo " Isolation Guarantee: Your real ~/.codex/config.toml is UNTOUCHED"
echo " Runtime state path:  ${REPO_DIR}/.foundry-guard-data/"
echo "================================================================"

if [[ ! -f "${REPO_DIR}/apps/web/dist/index.html" ]]; then
  echo "[1/3] Building Apple-minimalist Web Console..."
  (cd "${REPO_DIR}/apps/web" && npm install --no-audit --no-fund && npm run build)
else
  echo "[1/3] Web Console dist already built (run 'npm --prefix apps/web run build' to rebuild)."
fi

if [[ ! -x "${REPO_DIR}/.venv/bin/python" ]]; then
  echo "[2/3] Creating isolated Python virtual environment (.venv)..."
  python3 -m venv "${REPO_DIR}/.venv"
fi

echo "[2/3] Installing / verifying Foundry Guard server in .venv..."
"${REPO_DIR}/.venv/bin/pip" install --quiet -e "${REPO_DIR}/apps/server[dev]"

echo "[3/3] Starting Foundry Guard on http://127.0.0.1:${PORT} ..."
exec env FG_DB_PATH="${REPO_DIR}/.foundry-guard-data/foundry_guard.db" \
  "${REPO_DIR}/.venv/bin/uvicorn" foundry_guard.main:app --host 127.0.0.1 --port "${PORT}"
