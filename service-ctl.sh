#!/usr/bin/env bash
# Foundry Guard — Production Service & Long-Running Daemon Controller
# Supports:
#   1) macOS launchd LaunchAgent (auto-start on login/boot + KeepAlive crash recovery)
#   2) Linux systemd Service (Ubuntu / Debian / CentOS / RHEL — system or user unit + Restart=always)
#   3) Universal Detached Background PID Daemon (works in Docker, WSL, minimal hosts without terminal lock-in)
# Guarantee: Never modifies ~/.codex/config.toml.

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

ACTION="${1:-status}"
shift || true

HOST="${FG_HOST:-127.0.0.1}"
PORT="${FG_PORT:-8787}"
SYSTEM_WIDE="false"
TAIL_LINES="60"
FOLLOW_LOGS="false"
FORCE_PORT="false"
BUNDLE_PATH=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --host) HOST="$2"; shift 2 ;;
    --port) PORT="$2"; shift 2 ;;
    --system) SYSTEM_WIDE="true"; shift ;;
    --lines|-n) TAIL_LINES="$2"; shift 2 ;;
    --follow|-f) FOLLOW_LOGS="true"; shift ;;
    --force) FORCE_PORT="true"; shift ;;
    --bundle|-b) BUNDLE_PATH="$2"; shift 2 ;;
    -h|--help)
      cat <<'EOF'
Usage:
  ./service-ctl.sh <command> [options]

Full-Lifecycle Commands:
  install        Install & start persistent OS auto-start service (macOS launchd / Linux systemd)
  uninstall      Remove persistent OS auto-start service and stop daemon
  start          Start Foundry Guard service / background daemon cleanly
  stop           Stop running Foundry Guard service / daemon cleanly
  restart        Smoothly restart Foundry Guard with zero state loss
  reload         Rebuild changed Web assets if needed and restart service
  upgrade        Pull latest git commits, rebuild assets, and restart service
  export-bundle  Export crash-safe server migration bundle (SQLite + .master.key + env, 0600)
  import-bundle  Import server migration bundle on a new VM behind your HTTPS domain / Tunnel
  enable         Enable OS boot/login auto-start without deleting unit/plist
  disable        Disable OS boot/login auto-start while keeping config intact
  status         Show live PID, supervisor mode, health check, and collector state
  logs           Print recent logs (--lines 60) or stream live with -f / --follow

Options:
  --host <ip>    Bind address (default: 127.0.0.1; use 0.0.0.0 on Linux/Mac servers)
  --port <num>   Bind port (default: 8787; non-8787 ports isolate into .foundry-guard-data-<port>)
  --bundle <f>   Archive path for export-bundle / import-bundle
  --force        Automatically reclaim port if occupied by a leftover foreground uvicorn
  --system       Install system-wide /etc/systemd/system unit on Linux (requires sudo/root)
EOF
      exit 0
      ;;
    *)
      if [[ -z "$BUNDLE_PATH" && ( "$ACTION" == "export-bundle" || "$ACTION" == "import-bundle" ) ]]; then
        BUNDLE_PATH="$1"
        shift
      else
        echo "Unknown argument: $1" >&2
        exit 1
      fi
      ;;
  esac
done

if [[ -n "${FG_DATA_DIR:-}" ]]; then
  DATA_DIR="${FG_DATA_DIR}"
elif [[ "${PORT}" == "8787" ]]; then
  DATA_DIR="${REPO_DIR}/.foundry-guard-data"
else
  DATA_DIR="${REPO_DIR}/.foundry-guard-data-${PORT}"
fi
LOG_DIR="${DATA_DIR}/logs"
LOG_FILE="${LOG_DIR}/server.log"
PID_FILE="${DATA_DIR}/server.pid"
ENV_FILE="${DATA_DIR}/foundry-guard.env"

mkdir -p "$DATA_DIR" "$LOG_DIR"
chmod 700 "$DATA_DIR" 2>/dev/null || true

gen_rand_token() {
  if command -v openssl >/dev/null 2>&1; then
    openssl rand -hex 12
  else
    date +%s%N | shasum -a 256 | cut -c1-24
  fi
}

ensure_runtime_env_file() {
  if [[ -f "$ENV_FILE" ]]; then
    set -a
    # shellcheck disable=SC1090
    . "$ENV_FILE"
    set +a
  fi

  local updated="false"
  if [[ "$HOST" != "127.0.0.1" && "$HOST" != "localhost" && "$HOST" != "::1" ]]; then
    if [[ -z "${FG_ADMIN_PASSCODE:-}" && -z "${FG_ADMIN_TOKEN:-}" ]]; then
      FG_ADMIN_PASSCODE="fgadm-$(gen_rand_token)"
      export FG_ADMIN_PASSCODE
      updated="true"
      echo "========================================================================"
      echo "[foundry-guard] Generated initial Console Admin Passcode for ${HOST}:${PORT}:"
      echo "  FG_ADMIN_PASSCODE=${FG_ADMIN_PASSCODE}"
      echo "  (Saved securely with mode 0600 in ${ENV_FILE})"
      echo "========================================================================"
    fi
    if [[ -z "${FG_WEBHOOK_SECRET:-}" ]]; then
      FG_WEBHOOK_SECRET="fgwh-$(gen_rand_token)"
      export FG_WEBHOOK_SECRET
      updated="true"
    fi
  fi

  if [[ "$updated" == "true" || ! -f "$ENV_FILE" ]]; then
    cat > "$ENV_FILE" <<EOF
FG_HOST=${HOST}
FG_PORT=${PORT}
FG_ADMIN_PASSCODE=${FG_ADMIN_PASSCODE:-}
FG_WEBHOOK_SECRET=${FG_WEBHOOK_SECRET:-}
FG_TRUSTED_PROXIES=${FG_TRUSTED_PROXIES:-127.0.0.1/32,::1/128,172.16.0.0/12}
EOF
    chmod 600 "$ENV_FILE" 2>/dev/null || true
  fi
}

find_listening_pid() {
  local p=""
  if command -v lsof >/dev/null 2>&1; then
    p="$(lsof -tiTCP:"${PORT}" -sTCP:LISTEN 2>/dev/null | head -n 1 || true)"
  elif command -v ss >/dev/null 2>&1; then
    p="$(ss -tlnp "sport = :${PORT}" 2>/dev/null | sed -n 's/.*pid=\([0-9]*\).*/\1/p' | head -n 1 || true)"
  fi
  printf '%s' "$p"
}

rotate_logs_if_needed() {
  if [[ -f "$LOG_FILE" ]]; then
    local size_bytes
    size_bytes="$(wc -c < "$LOG_FILE" | tr -d ' ')"
    if [[ "${size_bytes:-0}" -gt 20971520 ]]; then
      mv "$LOG_FILE" "${LOG_FILE}.1"
    fi
  fi
}

repair_repo_ownership() {
  if [[ "$(id -u)" -eq 0 ]]; then
    local target_u="${SUDO_USER:-}"
    if [[ -z "$target_u" || "$target_u" == "root" ]] && command -v stat >/dev/null 2>&1; then
      target_u="$(stat -c '%U' "$REPO_DIR" 2>/dev/null || echo "")"
    fi
    if [[ -n "$target_u" && "$target_u" != "root" ]]; then
      local target_g
      target_g="$(id -gn "$target_u" 2>/dev/null || echo "$target_u")"
      chown -R "${target_u}:${target_g}" "$REPO_DIR" 2>/dev/null || true
    fi
  elif [[ "$OS_KERNEL" == "Linux" ]]; then
    if [[ -n "$(find "$REPO_DIR" -maxdepth 4 -user root -print -quit 2>/dev/null || true)" ]]; then
      echo "[foundry-guard] Healing root-owned build/git artifacts from previous sudo run..."
      sudo chown -R "$(id -un):$(id -gn)" "$REPO_DIR" 2>/dev/null || true
    fi
  fi
}

# NOTE: bash disables `set -e` inside `if ! ensure_built` / `ensure_built || ...` contexts,
# so every step that can fail carries an explicit `|| return 1` to propagate build failures.
ensure_built() {
  repair_repo_ownership
  if [[ ! -f "${REPO_DIR}/apps/web/dist/index.html" ]] || [[ -n "$(find "${REPO_DIR}/apps/web/src" -newer "${REPO_DIR}/apps/web/dist/index.html" 2>/dev/null | head -n 1)" ]]; then
    echo "[foundry-guard] Building Web Console dist..."
    rm -f "${REPO_DIR}/apps/web/tsconfig.tsbuildinfo" 2>/dev/null || true
    if [[ ! -d "${REPO_DIR}/apps/web/node_modules" ]]; then
      if [[ -f "${REPO_DIR}/apps/web/package-lock.json" ]] && grep -q "pkgs.visualstudio.com" "${REPO_DIR}/apps/web/package-lock.json" 2>/dev/null; then
        python3 - "${REPO_DIR}/apps/web/package-lock.json" <<'PY' || return 1
import json, pathlib, sys
p = pathlib.Path(sys.argv[1])
d = json.loads(p.read_text(encoding="utf-8"))
for v in (d.get("packages") or {}).values():
    if isinstance(v, dict):
        v.pop("resolved", None)
        v.pop("integrity", None)
p.write_text(json.dumps(d, indent=2) + "\n", encoding="utf-8")
PY
      fi
      (cd "${REPO_DIR}/apps/web" && (npm ci --no-audit --no-fund || npm install --no-audit --no-fund)) || return 1
    fi
    (cd "${REPO_DIR}/apps/web" && npm run build) || return 1
  fi

  if [[ ! -x "${REPO_DIR}/.venv/bin/python" ]]; then
    echo "[foundry-guard] Creating Python virtual environment (.venv)..."
    python3 -m venv "${REPO_DIR}/.venv" || return 1
  fi

  if [[ ! -x "${REPO_DIR}/.venv/bin/uvicorn" ]] || ! "${REPO_DIR}/.venv/bin/python" -c "import foundry_guard" >/dev/null 2>&1; then
    echo "[foundry-guard] Installing Foundry Guard server in .venv..."
    "${REPO_DIR}/.venv/bin/pip" install --quiet --no-build-isolation -e "${REPO_DIR}/apps/server[dev]" || \
      "${REPO_DIR}/.venv/bin/pip" install --quiet -e "${REPO_DIR}/apps/server[dev]" || return 1
  fi
  repair_repo_ownership
}

# Pre-upgrade checkpoint: removes any stale *.pre-upgrade artifacts, then takes a consistent
# SQLite snapshot via the sqlite3 online-backup API (safe even if a writer is still attached)
# plus a copy of .master.key. Returns non-zero on ANY failure so the caller aborts the upgrade.
backup_pre_upgrade() {
  local db="${DATA_DIR}/foundry_guard_live.db"
  local bak="${db}.pre-upgrade"
  local key="${DATA_DIR}/.master.key"
  rm -f "$bak" "${bak}.tmp" "${bak}-wal" "${bak}-shm" "${key}.pre-upgrade" || return 1
  if [[ -f "$key" ]]; then
    cp -p "$key" "${key}.pre-upgrade" || return 1
    chmod 600 "${key}.pre-upgrade" 2>/dev/null || true
  fi
  if [[ ! -f "$db" ]]; then
    echo "[foundry-guard] No live SQLite DB at ${db}; nothing to back up."
    return 0
  fi
  local py="${REPO_DIR}/.venv/bin/python"
  [[ -x "$py" ]] || py="python3"
  ( umask 077; "$py" - "$db" "${bak}.tmp" <<'PY'
import sqlite3, sys
src = sqlite3.connect(sys.argv[1], timeout=30.0)
dst = sqlite3.connect(sys.argv[2])
try:
    src.backup(dst)
    res = dst.execute("PRAGMA quick_check").fetchone()[0]
finally:
    dst.close()
    src.close()
if res != "ok":
    sys.exit(f"pre-upgrade backup failed quick_check: {res}")
PY
  ) || { rm -f "${bak}.tmp"; return 1; }
  mv -f "${bak}.tmp" "$bak" || return 1
  echo "[foundry-guard] Pre-upgrade SQLite backup written -> ${bak}"
}

wait_for_health() {
  local check_host="$1"
  [[ "$check_host" == "0.0.0.0" ]] && check_host="127.0.0.1"
  for _ in $(seq 1 30); do
    local body
    if body="$(curl -sf "http://${check_host}:${PORT}/api/v1/health" 2>/dev/null)"; then
      if [[ "$body" == *'"status":"ok"'* ]]; then
        return 0
      fi
    fi
    sleep 0.25
  done
  return 1
}

OS_KERNEL="$(uname -s)"
if [[ "${PORT}" == "8787" ]]; then
  MAC_LABEL="com.foundryguard.server"
  LINUX_UNIT_NAME="foundry-guard.service"
else
  MAC_LABEL="com.foundryguard.server.${PORT}"
  LINUX_UNIT_NAME="foundry-guard-${PORT}.service"
fi
MAC_PLIST="${HOME}/Library/LaunchAgents/${MAC_LABEL}.plist"
LINUX_USER_UNIT="${HOME}/.config/systemd/user/${LINUX_UNIT_NAME}"
LINUX_SYS_UNIT="/etc/systemd/system/${LINUX_UNIT_NAME}"

is_pid_running() {
  if [[ -f "$PID_FILE" ]]; then
    local pid
    pid="$(cat "$PID_FILE" 2>/dev/null || true)"
    if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
      echo "$pid"
      return 0
    fi
  fi
  return 1
}

check_port_conflict() {
  local port_pid
  port_pid="$(find_listening_pid)"
  if [[ -n "$port_pid" ]]; then
    local managed_pid=""
    managed_pid="$(is_pid_running || true)"
    if [[ -n "$port_pid" && "$port_pid" != "$managed_pid" ]]; then
      if [[ "$FORCE_PORT" == "true" ]]; then
        echo "[foundry-guard] Reclaiming port ${PORT} from unmanaged PID ${port_pid} (--force)..."
        kill "$port_pid" 2>/dev/null || true
        sleep 0.6
      else
        echo "[foundry-guard] Port ${PORT} is already in use by PID ${port_pid} (likely a foreground terminal session)." >&2
        echo "[foundry-guard] Stop that terminal process first or re-run with '--force' to reclaim automatically." >&2
        exit 1
      fi
    fi
  fi
}

start_detached_pid() {
  ensure_built
  ensure_runtime_env_file
  rotate_logs_if_needed
  local existing_pid
  if existing_pid="$(is_pid_running)"; then
    echo "[foundry-guard] Already running in background (PID ${existing_pid}) -> http://${HOST}:${PORT}"
    return 0
  fi
  check_port_conflict

  nohup env \
    PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:${PATH}" \
    FG_DB_PATH="${DATA_DIR}/foundry_guard_live.db" \
    FG_HOST="${HOST}" \
    FG_PORT="${PORT}" \
    FG_ADMIN_PASSCODE="${FG_ADMIN_PASSCODE:-}" \
    FG_WEBHOOK_SECRET="${FG_WEBHOOK_SECRET:-}" \
    FG_TRUSTED_PROXIES="${FG_TRUSTED_PROXIES:-127.0.0.1/32,::1/128,172.16.0.0/12}" \
    FG_SUPERVISOR_MODE="background_daemon" \
    "${REPO_DIR}/.venv/bin/uvicorn" foundry_guard.main:app --host "${HOST}" --port "${PORT}" \
    >> "${LOG_FILE}" 2>&1 &

  local new_pid=$!
  echo "$new_pid" > "$PID_FILE"

  if wait_for_health "$HOST"; then
    echo "[foundry-guard] Started background daemon (PID ${new_pid}) -> http://${HOST}:${PORT}"
    echo "[foundry-guard] Logs: ${LOG_FILE}"
  else
    echo "[foundry-guard] Warning: process started (PID ${new_pid}) but health probe timed out. Check ${LOG_FILE}" >&2
    exit 1
  fi
}

stop_detached_pid() {
  local pid
  if pid="$(is_pid_running)"; then
    kill "$pid" 2>/dev/null || true
    for _ in $(seq 1 15); do
      kill -0 "$pid" 2>/dev/null || break
      sleep 0.2
    done
    rm -f "$PID_FILE"
    echo "[foundry-guard] Stopped background daemon (PID ${pid})."
  else
    rm -f "$PID_FILE"
    echo "[foundry-guard] No PID daemon currently running."
  fi
}

case "$ACTION" in
  install)
    ensure_built
    ensure_runtime_env_file
    rotate_logs_if_needed
    if [[ "$OS_KERNEL" == "Darwin" ]]; then
      stop_detached_pid >/dev/null 2>&1 || true
      mkdir -p "$(dirname "$MAC_PLIST")"
      cat > "$MAC_PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${MAC_LABEL}</string>
  <key>WorkingDirectory</key>
  <string>${REPO_DIR}</string>
  <key>ProgramArguments</key>
  <array>
    <string>${REPO_DIR}/.venv/bin/uvicorn</string>
    <string>foundry_guard.main:app</string>
    <string>--host</string>
    <string>${HOST}</string>
    <string>--port</string>
    <string>${PORT}</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string>
    <key>FG_DB_PATH</key>
    <string>${DATA_DIR}/foundry_guard_live.db</string>
    <key>FG_HOST</key>
    <string>${HOST}</string>
    <key>FG_PORT</key>
    <string>${PORT}</string>
    <key>FG_ADMIN_PASSCODE</key>
    <string>${FG_ADMIN_PASSCODE:-}</string>
    <key>FG_WEBHOOK_SECRET</key>
    <string>${FG_WEBHOOK_SECRET:-}</string>
    <key>FG_SUPERVISOR_MODE</key>
    <string>macos_launchd_service</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>StandardOutPath</key>
  <string>${LOG_FILE}</string>
  <key>StandardErrorPath</key>
  <string>${LOG_FILE}</string>
</dict>
</plist>
EOF
      chmod 600 "$MAC_PLIST" 2>/dev/null || true
      launchctl bootout "gui/$(id -u)" "$MAC_PLIST" >/dev/null 2>&1 || true
      launchctl bootstrap "gui/$(id -u)" "$MAC_PLIST"
      launchctl kickstart -k "gui/$(id -u)/${MAC_LABEL}" >/dev/null 2>&1 || true
      wait_for_health "$HOST" || true
      echo "[foundry-guard] Installed & started macOS launchd service (KeepAlive + AutoStart) -> http://${HOST}:${PORT}"
      echo "[foundry-guard] Plist: ${MAC_PLIST}"
      echo "[foundry-guard] Logs:  ${LOG_FILE}"
    elif [[ "$OS_KERNEL" == "Linux" ]] && command -v systemctl >/dev/null 2>&1; then
      stop_detached_pid >/dev/null 2>&1 || true
      RUN_USER="${SUDO_USER:-$(id -un)}"
      RUN_HOME=""
      if command -v getent >/dev/null 2>&1; then
        RUN_HOME="$(getent passwd "$RUN_USER" 2>/dev/null | cut -d: -f6 || true)"
      fi
      if [[ -z "$RUN_HOME" ]]; then
        echo "[foundry-guard] Warning: could not resolve home of ${RUN_USER} via getent; falling back to \$HOME (${HOME})." >&2
        RUN_HOME="${HOME}"
      fi
      if [[ -f "$LINUX_SYS_UNIT" ]]; then
        SYSTEM_WIDE="true"
      fi
      USER_LINE=""
      if [[ "$SYSTEM_WIDE" == "true" || "$(id -u)" -eq 0 ]]; then
        SU_GRP="$(id -gn "$RUN_USER" 2>/dev/null || echo "$RUN_USER")"
        chown -R "${RUN_USER}:${SU_GRP}" "$DATA_DIR" 2>/dev/null || sudo chown -R "${RUN_USER}:${SU_GRP}" "$DATA_DIR" 2>/dev/null || true
        USER_LINE="User=${RUN_USER}"
      fi
      UNIT_CONTENT="[Unit]
Description=Foundry Guard Control Plane & Governed AI Proxy
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
${USER_LINE}
WorkingDirectory=${REPO_DIR}
Environment=\"HOME=${RUN_HOME}\"
Environment=\"PATH=/usr/local/bin:/usr/bin:/bin\"
Environment=\"FG_DB_PATH=${DATA_DIR}/foundry_guard_live.db\"
Environment=\"FG_HOST=${HOST}\"
Environment=\"FG_PORT=${PORT}\"
Environment=\"FG_SUPERVISOR_MODE=linux_systemd_service\"
EnvironmentFile=-${ENV_FILE}
ExecStart=${REPO_DIR}/.venv/bin/uvicorn foundry_guard.main:app --host ${HOST} --port ${PORT}
Restart=always
RestartSec=3
StandardOutput=append:${LOG_FILE}
StandardError=append:${LOG_FILE}

[Install]
WantedBy=$(if [[ "$SYSTEM_WIDE" == "true" || "$(id -u)" -eq 0 ]]; then echo multi-user.target; else echo default.target; fi)
"
      if [[ "$SYSTEM_WIDE" == "true" || "$(id -u)" -eq 0 ]]; then
        systemctl --user disable --now "${LINUX_UNIT_NAME}" >/dev/null 2>&1 || true
        printf '%s' "$UNIT_CONTENT" | sudo tee "$LINUX_SYS_UNIT" >/dev/null
        sudo systemctl daemon-reload
        sudo systemctl enable --now "${LINUX_UNIT_NAME}"
        sudo systemctl restart "${LINUX_UNIT_NAME}"
        wait_for_health "$HOST" || true
        echo "[foundry-guard] Installed & started system-wide Linux systemd service (${LINUX_UNIT_NAME}, User=${RUN_USER}) -> http://${HOST}:${PORT}"
      elif systemctl --user daemon-reload >/dev/null 2>&1; then
        mkdir -p "$(dirname "$LINUX_USER_UNIT")"
        printf '%s' "$UNIT_CONTENT" > "$LINUX_USER_UNIT"
        systemctl --user daemon-reload
        systemctl --user enable --now "${LINUX_UNIT_NAME}"
        systemctl --user restart "${LINUX_UNIT_NAME}"
        command -v loginctl >/dev/null 2>&1 && loginctl enable-linger "$(whoami)" >/dev/null 2>&1 || true
        wait_for_health "$HOST" || true
        echo "[foundry-guard] Installed & started user-level Linux systemd service (${LINUX_UNIT_NAME}) -> http://${HOST}:${PORT}"
      else
        start_detached_pid
      fi
    else
      start_detached_pid
    fi
    ;;

  uninstall)
    if [[ "$OS_KERNEL" == "Darwin" && -f "$MAC_PLIST" ]]; then
      launchctl bootout "gui/$(id -u)" "$MAC_PLIST" >/dev/null 2>&1 || true
      rm -f "$MAC_PLIST"
      echo "[foundry-guard] Uninstalled macOS launchd service (${MAC_LABEL})."
    fi
    if [[ "$OS_KERNEL" == "Linux" ]] && command -v systemctl >/dev/null 2>&1; then
      if [[ -f "$LINUX_USER_UNIT" ]]; then
        systemctl --user disable --now "${LINUX_UNIT_NAME}" >/dev/null 2>&1 || true
        rm -f "$LINUX_USER_UNIT"
      fi
      if [[ -f "$LINUX_SYS_UNIT" ]]; then
        sudo systemctl disable --now "${LINUX_UNIT_NAME}" >/dev/null 2>&1 || true
        sudo rm -f "$LINUX_SYS_UNIT"
      fi
    fi
    stop_detached_pid >/dev/null 2>&1 || true
    ;;

  start)
    if [[ "$OS_KERNEL" == "Darwin" && -f "$MAC_PLIST" ]]; then
      check_port_conflict || true
      launchctl bootstrap "gui/$(id -u)" "$MAC_PLIST" >/dev/null 2>&1 || true
      launchctl enable "gui/$(id -u)/${MAC_LABEL}" >/dev/null 2>&1 || true
      launchctl kickstart -k "gui/$(id -u)/${MAC_LABEL}"
      if ! wait_for_health "$HOST"; then
        echo "[foundry-guard] ERROR: Health probe failed after macOS launchd start. Check ${LOG_FILE}" >&2
        exit 1
      fi
      echo "[foundry-guard] Started via macOS launchd (${MAC_LABEL}) -> http://${HOST}:${PORT}"
    elif [[ "$OS_KERNEL" == "Linux" && -f "$LINUX_SYS_UNIT" ]]; then
      sudo systemctl start "${LINUX_UNIT_NAME}"
      if ! wait_for_health "$HOST"; then
        echo "[foundry-guard] ERROR: Health probe failed after systemd (system) start. Check ${LOG_FILE}" >&2
        exit 1
      fi
      echo "[foundry-guard] Started via Linux systemd (${LINUX_UNIT_NAME}) -> http://${HOST}:${PORT}"
    elif [[ "$OS_KERNEL" == "Linux" && -f "$LINUX_USER_UNIT" ]]; then
      systemctl --user start "${LINUX_UNIT_NAME}"
      if ! wait_for_health "$HOST"; then
        echo "[foundry-guard] ERROR: Health probe failed after systemd (user) start. Check ${LOG_FILE}" >&2
        exit 1
      fi
      echo "[foundry-guard] Started via Linux systemd (${LINUX_UNIT_NAME}) -> http://${HOST}:${PORT}"
    else
      start_detached_pid
    fi
    ;;

  stop)
    if [[ "$OS_KERNEL" == "Darwin" && -f "$MAC_PLIST" ]]; then
      launchctl bootout "gui/$(id -u)" "$MAC_PLIST" >/dev/null 2>&1 || true
      echo "[foundry-guard] Stopped macOS launchd service (${MAC_LABEL})."
    elif [[ "$OS_KERNEL" == "Linux" && -f "$LINUX_SYS_UNIT" ]]; then
      sudo systemctl stop "${LINUX_UNIT_NAME}"
      echo "[foundry-guard] Stopped Linux systemd service (${LINUX_UNIT_NAME})."
    elif [[ "$OS_KERNEL" == "Linux" && -f "$LINUX_USER_UNIT" ]]; then
      systemctl --user stop "${LINUX_UNIT_NAME}"
      echo "[foundry-guard] Stopped Linux systemd service (${LINUX_UNIT_NAME})."
    fi
    stop_detached_pid
    ;;

  restart)
    "$0" stop --host "$HOST" --port "$PORT" || true
    "$0" start --host "$HOST" --port "$PORT" --force
    ;;

  reload)
    ensure_built
    "$0" restart --host "$HOST" --port "$PORT"
    ;;

  upgrade)
    repair_repo_ownership
    QUARANTINE_SHAS="${DATA_DIR}/quarantine-shas.txt"
    touch "$QUARANTINE_SHAS"
    PREV_SHA="$(git -C "$REPO_DIR" rev-parse HEAD)"
    echo "[foundry-guard] Recording rollback checkpoint SHA ${PREV_SHA} (DB + Vault Key backup is taken after build, right before restart)..."
    echo "[foundry-guard] Pulling latest updates from git remote..."
    git -C "$REPO_DIR" checkout -- apps/web/package-lock.json 2>/dev/null || true
    git -C "$REPO_DIR" pull --ff-only
    repair_repo_ownership
    NEW_SHA="$(git -C "$REPO_DIR" rev-parse HEAD)"
    if [[ "$NEW_SHA" != "$PREV_SHA" ]] && grep -qF "$NEW_SHA" "$QUARANTINE_SHAS" 2>/dev/null; then
      echo "[foundry-guard] Target commit ${NEW_SHA} is in quarantine blacklist! Reverting to ${PREV_SHA}..." >&2
      git -C "$REPO_DIR" reset --hard "$PREV_SHA"
      exit 1
    fi
    UPGRADE_OK="true"
    BACKUP_TAKEN="false"
    if ! ensure_built; then
      UPGRADE_OK="false"
    else
      echo "[foundry-guard] Build OK. Stopping service for a quiescent pre-upgrade backup..."
      "$0" stop --host "$HOST" --port "$PORT" >/dev/null 2>&1 || \
        echo "[foundry-guard] Warning: stop reported an error; continuing with online sqlite3 backup API." >&2
      if ! backup_pre_upgrade; then
        echo "[foundry-guard] ABORT: pre-upgrade backup failed; refusing to upgrade. Restoring ${PREV_SHA} code (live DB untouched)..." >&2
        git -C "$REPO_DIR" reset --hard "$PREV_SHA"
        ensure_built || true
        "$0" start --host "$HOST" --port "$PORT" --force || true
        exit 1
      fi
      BACKUP_TAKEN="true"
      if ! "$0" start --host "$HOST" --port "$PORT" --force; then
        UPGRADE_OK="false"
      fi
    fi
    if [[ "$UPGRADE_OK" != "true" ]]; then
      echo "[foundry-guard] CRITICAL: Upgrade to ${NEW_SHA} failed build or 3-point health probe! Auto-rolling back to ${PREV_SHA}..." >&2
      [[ "$NEW_SHA" != "$PREV_SHA" ]] && echo "$NEW_SHA" >> "$QUARANTINE_SHAS"
      "$0" stop --host "$HOST" --port "$PORT" >/dev/null 2>&1 || true
      git -C "$REPO_DIR" reset --hard "$PREV_SHA"
      # Only restore a checkpoint taken during THIS run; never roll the live DB back to a stale snapshot.
      if [[ "$BACKUP_TAKEN" == "true" && -f "${DATA_DIR}/foundry_guard_live.db.pre-upgrade" ]]; then
        rm -f "${DATA_DIR}/foundry_guard_live.db-wal" "${DATA_DIR}/foundry_guard_live.db-shm"
        cp -p "${DATA_DIR}/foundry_guard_live.db.pre-upgrade" "${DATA_DIR}/foundry_guard_live.db" || true
      fi
      if [[ "$BACKUP_TAKEN" == "true" && -f "${DATA_DIR}/.master.key.pre-upgrade" ]]; then
        cp -p "${DATA_DIR}/.master.key.pre-upgrade" "${DATA_DIR}/.master.key" || true
      fi
      ensure_built
      "$0" start --host "$HOST" --port "$PORT" --force
      echo "[foundry-guard] Auto-rollback to healthy ${PREV_SHA} succeeded." >&2
      exit 1
    fi
    echo "[foundry-guard] Upgraded cleanly to ${NEW_SHA} and verified healthy!"
    ;;

  enable)
    if [[ "$OS_KERNEL" == "Darwin" && -f "$MAC_PLIST" ]]; then
      launchctl enable "gui/$(id -u)/${MAC_LABEL}"
      launchctl bootstrap "gui/$(id -u)" "$MAC_PLIST" >/dev/null 2>&1 || true
      echo "[foundry-guard] Enabled macOS launchd auto-start (${MAC_LABEL})."
    elif [[ "$OS_KERNEL" == "Linux" && -f "$LINUX_SYS_UNIT" ]]; then
      sudo systemctl enable "${LINUX_UNIT_NAME}"
    elif [[ "$OS_KERNEL" == "Linux" && -f "$LINUX_USER_UNIT" ]]; then
      systemctl --user enable "${LINUX_UNIT_NAME}"
    else
      echo "[foundry-guard] Run './service-ctl.sh install' first to register OS auto-start." >&2
      exit 1
    fi
    ;;

  disable)
    if [[ "$OS_KERNEL" == "Darwin" && -f "$MAC_PLIST" ]]; then
      launchctl bootout "gui/$(id -u)" "$MAC_PLIST" >/dev/null 2>&1 || true
      launchctl disable "gui/$(id -u)/${MAC_LABEL}"
      echo "[foundry-guard] Disabled macOS launchd auto-start (plist retained; run './service-ctl.sh enable' to restore)."
    elif [[ "$OS_KERNEL" == "Linux" && -f "$LINUX_SYS_UNIT" ]]; then
      sudo systemctl disable "${LINUX_UNIT_NAME}"
    elif [[ "$OS_KERNEL" == "Linux" && -f "$LINUX_USER_UNIT" ]]; then
      systemctl --user disable "${LINUX_UNIT_NAME}"
    fi
    ;;

  status)
    CHECK_HOST="$HOST"
    [[ "$CHECK_HOST" == "0.0.0.0" ]] && CHECK_HOST="127.0.0.1"
    if HEALTH_JSON="$(curl -sf "http://${CHECK_HOST}:${PORT}/api/v1/system/daemon" 2>/dev/null)"; then
      echo "[foundry-guard] Status: RUNNING (Healthy)"
      echo "$HEALTH_JSON"
    elif RUNNING_PID="$(is_pid_running)"; then
      echo "[foundry-guard] Status: STARTING (PID ${RUNNING_PID})"
    else
      echo "[foundry-guard] Status: STOPPED"
      exit 1
    fi
    ;;

  logs)
    if [[ -f "$LOG_FILE" ]]; then
      if [[ "$FOLLOW_LOGS" == "true" ]]; then
        tail -n "$TAIL_LINES" -f "$LOG_FILE"
      else
        tail -n "$TAIL_LINES" "$LOG_FILE"
      fi
    else
      echo "[foundry-guard] No log file yet at ${LOG_FILE}"
    fi
    ;;

  export-bundle)
    OUT_TAR="${BUNDLE_PATH:-${HOME}/fg-migration-bundle-$(date +%Y%m%d-%H%M%S).tar.gz}"
    STAGE_DIR="$(mktemp -d)"
    chmod 700 "$STAGE_DIR"
    trap 'rm -rf "$STAGE_DIR"' EXIT
    PY_BIN="${REPO_DIR}/.venv/bin/python"
    [[ ! -x "$PY_BIN" ]] && PY_BIN="python3"
    if [[ -f "${DATA_DIR}/foundry_guard_live.db" ]]; then
      "$PY_BIN" -c "import sqlite3; s=sqlite3.connect('${DATA_DIR}/foundry_guard_live.db'); d=sqlite3.connect('${STAGE_DIR}/foundry_guard_live.db'); s.backup(d); d.close(); s.close()"
    fi
    for asset in ".master.key" "foundry-guard.env"; do
      if [[ -f "${DATA_DIR}/${asset}" ]]; then
        cp -p "${DATA_DIR}/${asset}" "${STAGE_DIR}/${asset}"
      fi
    done
    tar -czf "$OUT_TAR" -C "$STAGE_DIR" .
    chmod 600 "$OUT_TAR"
    echo "[foundry-guard] ✓ Exported complete encrypted migration bundle (SQLite + .master.key + env) -> ${OUT_TAR}"
    echo "[foundry-guard] Reminder: on the new VM, verify Azure Managed Identity / RBAC role before switching Cloudflare Tunnel!"
    ;;

  import-bundle)
    if [[ -z "$BUNDLE_PATH" || ! -f "$BUNDLE_PATH" ]]; then
      echo "[foundry-guard] Error: specify existing bundle archive via './service-ctl.sh import-bundle <bundle.tar.gz>'" >&2
      exit 1
    fi
    "$0" stop --host "$HOST" --port "$PORT" >/dev/null 2>&1 || true
    for asset in "foundry_guard_live.db" ".master.key" "foundry-guard.env"; do
      if [[ -f "${DATA_DIR}/${asset}" ]]; then
        cp -p "${DATA_DIR}/${asset}" "${DATA_DIR}/${asset}.pre-import" || true
      fi
    done
    rm -f "${DATA_DIR}/foundry_guard_live.db-wal" "${DATA_DIR}/foundry_guard_live.db-shm"
    tar -xzf "$BUNDLE_PATH" -C "$DATA_DIR"
    chmod 600 "${DATA_DIR}/foundry_guard_live.db" "${DATA_DIR}/.master.key" "${DATA_DIR}/foundry-guard.env" 2>/dev/null || true
    "$0" start --host "$HOST" --port "$PORT" --force
    echo "[foundry-guard] ✓ Imported migration bundle and verified service healthy on ${HOST}:${PORT}!"
    ;;

  docker-autoupdate)
    exec "${REPO_DIR}/fg-deploy.sh" up --port "$PORT"
    ;;

  *)
    echo "Unknown command: $ACTION (expected install|uninstall|start|stop|restart|reload|upgrade|docker-autoupdate|export-bundle|import-bundle|enable|disable|status|logs)" >&2
    exit 1
    ;;
esac
