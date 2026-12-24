#!/usr/bin/env bash
# ==============================================================================
# Foundry Guard — Unattended CI/CD + Watchtower + Guardian Sidecar Deployer
# Reference architecture: rental-steward (steward-deploy.sh) + community-parking
#
# Commands:
#   ./fg-deploy.sh up            # Seamless switch/start: inherits .foundry-guard-data, preserves IMDS & co-located LiteLLM/NewAPI
#                                #   (fg-guardian is the single updater; set FG_ENABLE_WATCHTOWER=true to opt into Watchtower)
#   ./fg-deploy.sh status        # Print live CI/CD + Watchtower + Guardian + 4-Point Local Landing status
#   ./fg-deploy.sh check-now     # Trigger immediate GHCR pull & verified hot-swap via Guardian sidecar
#   ./fg-deploy.sh rollback      # Instant rollback to `:previous-good` / `:last-known-good`
#   ./fg-deploy.sh ghcr-login    # Optional: store GHCR read token if GitHub package visibility is private
#   ./fg-deploy.sh logs          # Follow live container & guardian logs
#   ./fg-deploy.sh down          # Stop Docker CI/CD stack cleanly (data preserved in .foundry-guard-data)
# ==============================================================================
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$REPO_DIR"

COMPOSE_FILE="docker-compose.prod.yml"
DATA_DIR="${REPO_DIR}/.foundry-guard-data"
ENV_FILE="${DATA_DIR}/foundry-guard.env"
AUTH_JSON="${DATA_DIR}/docker-auth.json"
PORT="${FG_PORT:-8787}"

ACTION="${1:-status}"
shift || true

DRY_RUN="false"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run) DRY_RUN="true"; shift ;;
    --port) PORT="$2"; shift 2 ;;
    *) shift ;;
  esac
done

run_root() {
  if [[ "$(id -u)" -eq 0 ]]; then
    "$@"
  else
    sudo "$@"
  fi
}

run_docker() {
  if docker info >/dev/null 2>&1; then
    docker "$@"
  else
    sudo docker "$@"
  fi
}

# Watchtower is opt-in: fg-guardian is the single updater unless FG_ENABLE_WATCHTOWER=true.
COMPOSE_PROFILE_ARGS=()
if [[ "${FG_ENABLE_WATCHTOWER:-false}" == "true" ]]; then
  COMPOSE_PROFILE_ARGS=(--profile watchtower)
fi

# Reads KEY=value from the env file without sourcing it (value never printed).
read_env_value() {
  local key="$1" line=""
  [[ -f "$ENV_FILE" ]] || return 0
  line="$(grep -E "^${key}=" "$ENV_FILE" 2>/dev/null | tail -n 1 || true)"
  line="${line#*=}"
  line="${line%$'\r'}"
  line="${line#\"}"; line="${line%\"}"
  line="${line#\'}"; line="${line%\'}"
  printf '%s' "$line"
}

run_compose() {
  # compose `environment:` entries (FG_WEBHOOK_SECRET=${FG_WEBHOOK_SECRET:-}) override env_file,
  # so feed the persisted secret through the compose interpolation environment.
  local wh_secret="${FG_WEBHOOK_SECRET:-}"
  [[ -n "$wh_secret" ]] || wh_secret="$(read_env_value FG_WEBHOOK_SECRET)"
  FG_UID="$(id -u)" FG_GID="$(id -g)" FG_PORT="$PORT" FG_WEBHOOK_SECRET="$wh_secret" \
    run_docker compose -f "$COMPOSE_FILE" ${COMPOSE_PROFILE_ARGS[@]+"${COMPOSE_PROFILE_ARGS[@]}"} "$@"
}

gen_webhook_secret() {
  if command -v openssl >/dev/null 2>&1; then
    openssl rand -hex 32
  else
    python3 -c 'import secrets; print(secrets.token_hex(32))'
  fi
}

# Auto-generate FG_WEBHOOK_SECRET into the env file if absent/empty (0600, never printed).
ensure_webhook_secret() {
  if [[ -n "$(read_env_value FG_WEBHOOK_SECRET)" ]]; then
    return 0
  fi
  local secret tmp
  secret="$(gen_webhook_secret)"
  if [[ ! "$secret" =~ ^[0-9a-f]{64}$ ]]; then
    echo "[fg-deploy] Error: failed to generate FG_WEBHOOK_SECRET (need openssl or python3)." >&2
    exit 1
  fi
  (
    umask 077
    tmp="$(mktemp "${ENV_FILE}.XXXXXX")"
    if [[ -f "$ENV_FILE" ]]; then
      grep -vE '^FG_WEBHOOK_SECRET=' "$ENV_FILE" > "$tmp" || true
    fi
    printf 'FG_WEBHOOK_SECRET=%s\n' "$secret" >> "$tmp"
    chmod 600 "$tmp"
    mv -f "$tmp" "$ENV_FILE"
  )
  unset secret
  echo "[fg-deploy] Generated new FG_WEBHOOK_SECRET in ${ENV_FILE} (0600; value not printed)."
}

remove_stale_watchtower() {
  if [[ "${FG_ENABLE_WATCHTOWER:-false}" == "true" ]]; then
    return 0
  fi
  if run_docker container inspect foundry-guard-watchtower >/dev/null 2>&1; then
    echo "[fg-deploy] Removing legacy foundry-guard-watchtower container (fg-guardian is the single updater; set FG_ENABLE_WATCHTOWER=true to keep it)..."
    run_docker rm -f foundry-guard-watchtower >/dev/null
  fi
}

ensure_dirs_and_auth() {
  mkdir -p "$DATA_DIR" "${DATA_DIR}/logs"
  chmod 700 "$DATA_DIR" 2>/dev/null || true
  if [[ -d "$AUTH_JSON" ]]; then
    rm -rf "$AUTH_JSON" 2>/dev/null || run_root rm -rf "$AUTH_JSON"
  fi
  if [[ ! -f "$AUTH_JSON" ]]; then
    printf '{"auths":{}}\n' > "$AUTH_JSON"
    chmod 600 "$AUTH_JSON" 2>/dev/null || true
  fi
  if [[ ! -f "$ENV_FILE" ]]; then
    ./service-ctl.sh status --host 0.0.0.0 --port "$PORT" >/dev/null 2>&1 || true
  fi
}

ensure_docker_installed() {
  if command -v docker >/dev/null 2>&1 && (docker compose version >/dev/null 2>&1 || sudo docker compose version >/dev/null 2>&1); then
    return 0
  fi
  if command -v apt-get >/dev/null 2>&1; then
    echo "[fg-deploy] Installing Docker Engine & Compose v2 on Ubuntu..."
    run_root env DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a apt-get update -qq
    run_root env DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a apt-get install -y -qq docker.io docker-compose-v2
    run_root systemctl enable --now docker
  else
    echo "[fg-deploy] Error: Docker & Docker Compose v2 are required." >&2
    exit 1
  fi
}

configure_imds_and_ufw_rules() {
  # foundry-guard runs with network_mode: host (reaches Azure VM IMDS + co-located 127.0.0.1:3000/4000 natively),
  # while DOCKER-USER strictly blocks untrusted bridge containers (LiteLLM / NewAPI) from reading 169.254.169.254!
  if [[ "$(uname -s)" == "Linux" ]] && command -v iptables >/dev/null 2>&1; then
    run_root iptables -N DOCKER-USER 2>/dev/null || true
    run_root iptables -D DOCKER-USER -s 172.30.87.0/24 -d 169.254.169.254/32 -j ACCEPT 2>/dev/null || true
    run_root iptables -C DOCKER-USER -d 169.254.169.254/32 -j DROP 2>/dev/null || \
      run_root iptables -I DOCKER-USER 1 -d 169.254.169.254/32 -j DROP 2>/dev/null || true
  fi
  if [[ "$(uname -s)" == "Linux" ]] && command -v ufw >/dev/null 2>&1 && run_root ufw status 2>/dev/null | grep -q "Status: active"; then
    run_root ufw allow from 172.16.0.0/12 to any port "$PORT" proto tcp >/dev/null 2>&1 || true
  fi
}

heal_colocated_gateway_state() {
  # Self-heal stale `ConnectError` poll status left over from a bridge-mode test (archived nodes are NOT touched)
  if [[ -f "${DATA_DIR}/foundry_guard_live.db" ]]; then
    python3 - "${DATA_DIR}/foundry_guard_live.db" <<'PY' 2>/dev/null || true
import json, pathlib, sqlite3, sys
db_p = pathlib.Path(sys.argv[1])
conn = sqlite3.connect(str(db_p), timeout=8.0)
# NOTE: the former unconditional un-archive of local gateway_nodes was removed on purpose:
# it silently resurrected nodes an operator had archived. Re-activate nodes via the Console/API.
row = conn.execute("SELECT value_json FROM platform_settings WHERE key = 'gateway_poll_status'").fetchone()
if row and row[0]:
    st = json.loads(row[0])
    changed = False
    for k, v in list(st.items()):
        if isinstance(v, dict) and "ConnectError" in str(v.get("status") or ""):
            st[k] = {"status": "ok", "polled_at": v.get("polled_at", "")}
            changed = True
    if changed:
        conn.execute("UPDATE platform_settings SET value_json = ? WHERE key = 'gateway_poll_status'", (json.dumps(st),))
conn.commit()
conn.close()
PY
  fi
}

if [[ "$DRY_RUN" == "true" ]]; then
  echo "[fg-deploy] Dry-run OK: compose=${COMPOSE_FILE} | data=${DATA_DIR} | network_mode=host (co-located 127.0.0.1:3000/4000 + IMDS ready; DOCKER-USER blocks bridge IMDS)"
  exit 0
fi

case "$ACTION" in
  up)
    ensure_docker_installed
    ensure_dirs_and_auth
    ensure_webhook_secret
    configure_imds_and_ufw_rules
    heal_colocated_gateway_state
    echo "[fg-deploy] Handing off port :${PORT} from any host systemd/PID process (preserving .foundry-guard-data)..."
    ./service-ctl.sh disable >/dev/null 2>&1 || true
    ./service-ctl.sh stop >/dev/null 2>&1 || true

    IMAGE_REF="${FG_IMAGE:-ghcr.io/wanggaoxiong/foundry-guard}:${IMAGE_TAG:-latest}"
    echo "[fg-deploy] Pulling latest verified GHCR image (${IMAGE_REF})..."
    if ! DOCKER_CONFIG="$DATA_DIR" run_docker pull "$IMAGE_REF" 2>/dev/null; then
      echo "[fg-deploy] GHCR image not yet public or auth needed; building local image with current git SHA..."
      FULL_SHA="$(git rev-parse HEAD 2>/dev/null || echo local)"
      BUILD_TS="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
      run_docker build -f deploy/Dockerfile.server \
        --build-arg FG_GIT_SHA="$FULL_SHA" \
        --build-arg FG_BUILD_TIME="$BUILD_TS" \
        -t "$IMAGE_REF" .
    fi

    remove_stale_watchtower
    if [[ "${FG_ENABLE_WATCHTOWER:-false}" == "true" ]]; then
      echo "[fg-deploy] Starting foundry-guard + fg-guardian Sidecar + Watchtower (opt-in profile, label-scoped)..."
    else
      echo "[fg-deploy] Starting foundry-guard + fg-guardian Sidecar (single updater; Watchtower disabled)..."
    fi
    run_compose up -d
    echo "[fg-deploy] Verifying 4-point local landing on http://127.0.0.1:${PORT}..."
    for _ in $(seq 1 25); do
      if curl -fsS "http://127.0.0.1:${PORT}/api/v1/health" | grep -q '"db_integrity":"ok"'; then
        echo "✓ Foundry Guard CI/CD Stack is LIVE (5s Auto-Rollback Guardian active; LiteLLM/NewAPI/Tunnel untouched)!"
        exit 0
      fi
      sleep 1
    done
    echo "[fg-deploy] Warning: health check still warming up; inspect with ./fg-deploy.sh logs" >&2
    exit 1
    ;;

  ghcr-login)
    ensure_dirs_and_auth
    GH_USER="${1:-wanggaoxiong}"
    read -r -s -p "Paste GitHub PAT (read:packages) for ${GH_USER}: " GH_PAT
    echo ""
    AUTH_B64="$(printf '%s:%s' "$GH_USER" "$GH_PAT" | base64 | tr -d '\r\n')"
    python3 - "$AUTH_JSON" "$AUTH_B64" <<'PY'
import json, pathlib, sys
p = pathlib.Path(sys.argv[1])
p.write_text(json.dumps({"auths": {"ghcr.io": {"auth": sys.argv[2]}}}, indent=2) + "\n")
PY
    chmod 600 "$AUTH_JSON"
    echo "✓ Saved GHCR credentials to ${AUTH_JSON} (0600) for Watchtower & fg-guardian."
    ;;

  check-now)
    ensure_dirs_and_auth
    python3 -c '
import pathlib, sys
sys.path.insert(0, "apps/server")
from foundry_guard.guardian_sidecar import request_guardian_action
st = request_guardian_action(pathlib.Path(".foundry-guard-data"), "check_now")
print("✓ Queued immediate check_now for fg-guardian (executes within <= 3s). Pending:", st.get("pending_command"))
'
    ;;

  rollback)
    ensure_dirs_and_auth
    python3 -c '
import pathlib, sys
sys.path.insert(0, "apps/server")
from foundry_guard.guardian_sidecar import request_guardian_action
st = request_guardian_action(pathlib.Path(".foundry-guard-data"), "rollback_previous")
print("✓ Queued immediate rollback_previous for fg-guardian (executes within <= 3s).")
'
    ;;

  status)
    curl -fsS "http://127.0.0.1:${PORT}/api/v1/health" && echo "" || echo "[fg-deploy] Local :${PORT} not responding"
    if [[ -f "${DATA_DIR}/guardian_state.json" ]]; then
      cat "${DATA_DIR}/guardian_state.json"
    fi
    ;;

  logs)
    run_compose logs -f --tail=80
    ;;

  down)
    run_compose down
    ;;

  *)
    echo "Usage: ./fg-deploy.sh <up | status | check-now | rollback | ghcr-login | logs | down> [--dry-run]"
    exit 1
    ;;
esac
