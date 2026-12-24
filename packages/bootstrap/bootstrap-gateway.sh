#!/usr/bin/env bash
# Foundry Guard — Idempotent Gateway Bootstrapper for LiteLLM & NewAPI
# Supports Ubuntu/Debian Linux and macOS (Apple Silicon & Intel).
# Principle: Detect first -> Adopt without reinstalling if present -> Provision cleanly if absent.

set -euo pipefail

ENGINE="litellm"            # litellm | newapi
MODE="auto"                 # auto | check-only | adopt-only | provision
PORT=""
PORT_EXPLICIT="false"
BIND_HOST="127.0.0.1"       # Default loopback to prevent bypassing UFW on public VMs; pass 0.0.0.0 for LAN/WAN
INSTALL_DIR="${HOME}/.foundry-guard/gateway"
AZURE_ENDPOINT=""
AZURE_API_KEY="${FG_BOOTSTRAP_AZURE_API_KEY:-}"
AZURE_AD_TOKEN="${FG_BOOTSTRAP_AD_TOKEN:-}"
AZURE_MODEL="gpt-5.4"
AZURE_API_VERSION="2025-04-01-preview"
CALLBACK_URL=""
ADMIN_KEY="${FG_BOOTSTRAP_ADMIN_KEY:-}"
IMAGE_REGISTRY=""
DRY_RUN="false"
JSON_ONLY="false"
SKIP_INLINE_CHANNEL="false"
KEEP_EXISTING_CONFIG="false"
# Single source of truth for the LiteLLM release: used by BOTH the compose image tag and the native uvx fallback.
LITELLM_VERSION="1.63.11"
LITELLM_IMAGE_TAG="main-v${LITELLM_VERSION}-stable"

usage() {
  cat <<'EOF'
Usage:
  bootstrap-gateway.sh [options]

Options:
  --engine <litellm|newapi>       Gateway engine to inspect/deploy (default: litellm)
  --mode <auto|check-only|adopt-only|provision|stop|teardown|purge>
                                  Execution mode (default: auto)
  --port <number>                 Target gateway port (default: 4000 for litellm, 3000 for newapi)
  --install-dir <path>            Directory for compose & config artifacts
  --azure-endpoint <url>          Optional Azure Foundry endpoint to wire automatically
  --azure-api-key <key>           Optional Azure Foundry credential or virtual key
  --azure-model <deployment>      Model deployment name (default: gpt-5.4)
  --callback-url <url>            Foundry Guard telemetry webhook URL
  --admin-key <token>             Existing or desired gateway master/admin key
  --dry-run                       Validate & generate manifests without starting containers
  --json-only                     Emit only structured JSON summary on stdout
  -h, --help                      Show this help message
EOF
}

log_step() {
  if [[ "$JSON_ONLY" != "true" ]]; then
    printf '[foundry-guard] %s\n' "$*" >&2
  fi
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --engine) ENGINE="$2"; shift 2 ;;
    --mode) MODE="$2"; shift 2 ;;
    --port) PORT="$2"; PORT_EXPLICIT="true"; shift 2 ;;
    --bind-host) BIND_HOST="$2"; shift 2 ;;
    --install-dir) INSTALL_DIR="$2"; shift 2 ;;
    --azure-endpoint) AZURE_ENDPOINT="$2"; shift 2 ;;
    --azure-api-key) AZURE_API_KEY="$2"; shift 2 ;;
    --azure-model) AZURE_MODEL="$2"; shift 2 ;;
    --callback-url) CALLBACK_URL="$2"; shift 2 ;;
    --admin-key) ADMIN_KEY="$2"; shift 2 ;;
    --image-registry) IMAGE_REGISTRY="${2%/}/"; shift 2 ;;
    --skip-inline-channel) SKIP_INLINE_CHANNEL="true"; shift ;;
    --keep-existing-config) KEEP_EXISTING_CONFIG="true"; shift ;;
    --dry-run) DRY_RUN="true"; shift ;;
    --json-only) JSON_ONLY="true"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown argument: $1" >&2; usage; exit 1 ;;
  esac
done

if [[ "$ENGINE" != "litellm" && "$ENGINE" != "newapi" ]]; then
  echo "Invalid --engine: $ENGINE (expected litellm or newapi)" >&2
  exit 1
fi

if [[ -z "$PORT" ]]; then
  if [[ "$ENGINE" == "litellm" ]]; then
    PORT="4000"
  else
    PORT="3000"
  fi
fi

# 1. OS & Architecture Probe
OS_KERNEL="$(uname -s)"
CPU_ARCH="$(uname -m)"
OS_FAMILY="unknown"
DISTRO_ID="unknown"

if [[ "$OS_KERNEL" == "Darwin" ]]; then
  OS_FAMILY="macos"
  DISTRO_ID="macos-$(sw_vers -productVersion 2>/dev/null || echo unknown)"
elif [[ "$OS_KERNEL" == "Linux" ]]; then
  OS_FAMILY="linux"
  if [[ -f /etc/os-release ]]; then
    # shellcheck disable=SC1091
    . /etc/os-release
    DISTRO_ID="${ID:-linux}-${VERSION_ID:-unknown}"
  fi
fi

DOCKER_AVAILABLE="false"
DOCKER_RUNNING="false"
DOCKER_PREFIX=()
if command -v docker >/dev/null 2>&1; then
  DOCKER_AVAILABLE="true"
  if docker info >/dev/null 2>&1; then
    DOCKER_RUNNING="true"
    DOCKER_PREFIX=(docker)
  elif [[ "$OS_FAMILY" == "linux" ]] && sudo -n docker info >/dev/null 2>&1; then
    DOCKER_RUNNING="true"
    DOCKER_PREFIX=(sudo -n docker)
  fi
fi

run_docker() {
  if [[ "${#DOCKER_PREFIX[@]}" -gt 0 ]]; then
    "${DOCKER_PREFIX[@]}" "$@"
  else
    docker "$@"
  fi
}

UV_AVAILABLE="false"
if command -v uv >/dev/null 2>&1; then
  UV_AVAILABLE="true"
fi

log_step "Step 1/5 Probed host: os=${OS_FAMILY} (${DISTRO_ID}), arch=${CPU_ARCH}, docker_running=${DOCKER_RUNNING}"

# 2. Idempotent Existing-Instance Sniffer
EXISTING_DETECTED="false"
DETECTION_SOURCE="none"
DETECTED_VERSION="unknown"
RESPONSES_API_READY="true"

# 2a. Check HTTP health endpoints on target port first (works for Docker, systemd, launchd, brew)
# Strict fingerprinting: only adopt when the endpoint positively identifies the engine. If the port
# answers HTTP but does not fingerprint, mark it `ambiguous` and refuse to adopt OR provision.
AMBIGUOUS="false"
AMBIGUOUS_REASON=""
if command -v curl >/dev/null 2>&1; then
  if [[ "$ENGINE" == "litellm" ]]; then
    HTTP_CODE="$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 "http://127.0.0.1:${PORT}/health/liveliness" || true)"
    if [[ -n "$HTTP_CODE" && "$HTTP_CODE" != "000" ]]; then
      READY_BODY="$(curl -s --max-time 3 "http://127.0.0.1:${PORT}/health/readiness" | tr -d '\n' || true)"
      LITELLM_VER_FOUND="$(printf '%s' "$READY_BODY" | sed -n 's/.*"litellm_version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' || true)"
      if [[ "$HTTP_CODE" == "200" && -n "$LITELLM_VER_FOUND" ]]; then
        EXISTING_DETECTED="true"
        DETECTION_SOURCE="http_health"
        DETECTED_VERSION="$LITELLM_VER_FOUND"
      else
        AMBIGUOUS="true"
        AMBIGUOUS_REASON="port ${PORT} answers HTTP (liveliness=${HTTP_CODE}) but /health/readiness does not report litellm_version"
      fi
    fi
  else
    NEWAPI_SUCCESS_RE='"success"[[:space:]]*:[[:space:]]*true'
    HTTP_CODE="$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 "http://127.0.0.1:${PORT}/api/status" || true)"
    STATUS_BODY=""
    if [[ -n "$HTTP_CODE" && "$HTTP_CODE" != "000" ]]; then
      STATUS_BODY="$(curl -s --max-time 2 "http://127.0.0.1:${PORT}/api/status" || true)"
    fi
    if [[ "$STATUS_BODY" =~ $NEWAPI_SUCCESS_RE && "$STATUS_BODY" == *'"version"'* ]]; then
      EXISTING_DETECTED="true"
      DETECTION_SOURCE="http_status"
      DETECTED_VERSION="$(printf '%s' "$STATUS_BODY" | tr -d '\n' | sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' || true)"
      [[ -z "$DETECTED_VERSION" ]] && DETECTED_VERSION="active"
    elif [[ -n "$HTTP_CODE" && "$HTTP_CODE" != "000" ]]; then
      AMBIGUOUS="true"
      AMBIGUOUS_REASON="port ${PORT} answers HTTP (/api/status=${HTTP_CODE}) but body lacks the NewAPI fingerprint (success=true + version)"
    fi
  fi
fi
if [[ "$AMBIGUOUS" == "true" ]]; then
  DETECTION_SOURCE="ambiguous"
fi

# 2b. Check running Docker containers when probing default port
if [[ "$EXISTING_DETECTED" == "false" && "$AMBIGUOUS" == "false" && "$PORT_EXPLICIT" == "false" && "$DOCKER_RUNNING" == "true" ]]; then
  if [[ "$ENGINE" == "litellm" ]]; then
    MATCHED_CONTAINER="$(run_docker ps --format '{{.Names}}|{{.Image}}' | grep -Ei 'litellm' | head -n 1 || true)"
  else
    MATCHED_CONTAINER="$(run_docker ps --format '{{.Names}}|{{.Image}}' | grep -Ei 'new-api|newapi|one-api' | head -n 1 || true)"
  fi
  if [[ -n "$MATCHED_CONTAINER" ]]; then
    EXISTING_DETECTED="true"
    DETECTION_SOURCE="docker_container:${MATCHED_CONTAINER%%|*}"
    DETECTED_VERSION="${MATCHED_CONTAINER##*|}"
  fi
fi

# 2c. Check local process table for native daemon installs (strictly excluding self, parent shell, pytest & grep!)
if [[ "$EXISTING_DETECTED" == "false" && "$AMBIGUOUS" == "false" && "$PORT_EXPLICIT" == "false" ]]; then
  SELF_PID="$$"
  PARENT_PID="${PPID:-0}"
  if [[ "$ENGINE" == "litellm" ]]; then
    NATIVE_MATCH="$(ps -eo pid=,args= 2>/dev/null | awk -v sp="$SELF_PID" -v pp="$PARENT_PID" '
      $1 != sp && $1 != pp && $0 !~ /bootstrap-gateway\.sh/ && $0 !~ /pytest/ && $0 !~ /awk/ {
        if ($0 ~ /(^|[[:space:]]|\/)litellm([[:space:]]|$)/) { print $1; exit }
      }
    ' || true)"
    if [[ -n "$NATIVE_MATCH" ]]; then
      EXISTING_DETECTED="true"
      DETECTION_SOURCE="local_process:litellm"
      DETECTED_VERSION="native-process"
    fi
  elif [[ "$ENGINE" == "newapi" ]]; then
    NATIVE_MATCH="$(ps -eo pid=,args= 2>/dev/null | awk -v sp="$SELF_PID" -v pp="$PARENT_PID" '
      $1 != sp && $1 != pp && $0 !~ /bootstrap-gateway\.sh/ && $0 !~ /pytest/ && $0 !~ /awk/ {
        if ($0 ~ /(^|[[:space:]]|\/)(new-api|one-api)([[:space:]]|$)/) { print $1; exit }
      }
    ' || true)"
    if [[ -n "$NATIVE_MATCH" ]]; then
      EXISTING_DETECTED="true"
      DETECTION_SOURCE="local_process:new-api"
      DETECTED_VERSION="native-process"
    fi
  fi
fi

log_step "Step 2/5 Sniffer result: engine=${ENGINE}, existing_detected=${EXISTING_DETECTED}, source=${DETECTION_SOURCE}"

gen_secret() {
  if command -v openssl >/dev/null 2>&1; then
    openssl rand -hex 16
  else
    date +%s%N | shasum -a 256 | cut -c1-32
  fi
}

emit_json() {
  local action="$1"
  local skipped="$2"
  local message="$3"
  local endpoint_url="http://127.0.0.1:${PORT}"
  cat <<EOF
{
  "engine": "${ENGINE}",
  "action": "${action}",
  "skipped_install": ${skipped},
  "existing_detected": ${EXISTING_DETECTED},
  "detection_source": "${DETECTION_SOURCE}",
  "detected_version": "${DETECTED_VERSION}",
  "os_family": "${OS_FAMILY}",
  "distro": "${DISTRO_ID}",
  "arch": "${CPU_ARCH}",
  "docker_running": ${DOCKER_RUNNING},
  "port": ${PORT},
  "endpoint": "${endpoint_url}",
  "install_dir": "${INSTALL_DIR}",
  "responses_api_ready": ${RESPONSES_API_READY},
  "dry_run": ${DRY_RUN},
  "message": "${message}"
}
EOF
}

# 3. Mode Dispatch (Strict Idempotency & Clean Lifecycle Teardown/Purge)
if [[ "$MODE" == "stop" || "$MODE" == "teardown" || "$MODE" == "purge" ]]; then
  CLEAN_DIR="${INSTALL_DIR%/}"
  if [[ "$DRY_RUN" != "true" && "$DOCKER_RUNNING" == "true" && -n "$CLEAN_DIR" && -f "${CLEAN_DIR}/docker-compose.yml" ]]; then
    if [[ "$MODE" == "stop" ]]; then
      (cd "$CLEAN_DIR" && run_docker compose stop </dev/null >&2 || true)
    elif [[ "$MODE" == "teardown" ]]; then
      (cd "$CLEAN_DIR" && run_docker compose down --remove-orphans </dev/null >&2 || true)
    else
      (cd "$CLEAN_DIR" && run_docker compose down -v --remove-orphans </dev/null >&2 || true)
    fi
  fi
  if [[ "$MODE" == "purge" && "$DRY_RUN" != "true" && -n "$CLEAN_DIR" && ! -L "$CLEAN_DIR" && -d "$CLEAN_DIR" ]]; then
    REAL_DIR="$(cd -P -- "$CLEAN_DIR" 2>/dev/null && pwd -P || true)"
    if [[ "$REAL_DIR" == /*/*/* && "$(basename "$REAL_DIR")" == gateway* && ( -f "${REAL_DIR}/gateway-credentials.env" || -f "${REAL_DIR}/docker-compose.yml" ) ]]; then
      rm -rf -- "$REAL_DIR"
    fi
  fi
  emit_json "${MODE}_completed" "true" "Completed ${MODE} lifecycle operation for ${ENGINE} on port ${PORT}."
  exit 0
fi

ensure_linux_imds_shield() {
  if [[ "$OS_FAMILY" == "linux" && "$DRY_RUN" != "true" ]] && command -v iptables >/dev/null 2>&1; then
    if [[ "$(id -u)" -eq 0 ]]; then
      (iptables -N DOCKER-USER 2>/dev/null || true; iptables -C DOCKER-USER -d 169.254.169.254/32 -j DROP 2>/dev/null || iptables -I DOCKER-USER 1 -d 169.254.169.254/32 -j DROP 2>/dev/null) && touch /run/foundry-guard-imds-shield 2>/dev/null || true
    elif sudo -n true >/dev/null 2>&1; then
      (sudo -n iptables -N DOCKER-USER 2>/dev/null || true; sudo -n iptables -C DOCKER-USER -d 169.254.169.254/32 -j DROP 2>/dev/null || sudo -n iptables -I DOCKER-USER 1 -d 169.254.169.254/32 -j DROP 2>/dev/null) && sudo -n touch /run/foundry-guard-imds-shield 2>/dev/null || true
    fi
  fi
}

if [[ "$MODE" == "check-only" ]]; then
  if [[ "$AMBIGUOUS" == "true" ]]; then
    emit_json "checked" "true" "Environment inspection completed without changes; ambiguous listener: ${AMBIGUOUS_REASON}."
  else
    emit_json "checked" "true" "Environment inspection completed without changes."
  fi
  exit 0
fi

# Ambiguous listener on the target port: never adopt an unidentified service, never provision over it.
if [[ "$AMBIGUOUS" == "true" ]]; then
  {
    echo "[foundry-guard] AMBIGUOUS: ${AMBIGUOUS_REASON}."
    echo "[foundry-guard] Refusing to adopt (cannot confirm it is ${ENGINE}) and refusing to provision (port ${PORT} is occupied)."
    echo "[foundry-guard] Guidance: verify what listens on ${PORT} (e.g. 'ss -tlnp | grep :${PORT}'), then either"
    echo "[foundry-guard]   - fix/upgrade that ${ENGINE} instance so its health endpoint fingerprints correctly and re-run, or"
    echo "[foundry-guard]   - re-run with '--port <free-port>' to provision a fresh ${ENGINE} instance."
  } >&2
  emit_json "ambiguous" "true" "Port ${PORT} answers HTTP but does not fingerprint as ${ENGINE}; not adopted and not provisioned."
  exit 3
fi

if [[ "$EXISTING_DETECTED" == "true" ]]; then
  ensure_linux_imds_shield
  log_step "Step 3/5 Existing ${ENGINE} instance detected (${DETECTION_SOURCE}) -> Entering Adopt Mode (skipping installation)."
  if [[ "$ENGINE" == "newapi" && "$DOCKER_RUNNING" == "true" && "$DRY_RUN" != "true" && -f "${INSTALL_DIR}/docker-compose.yml" && -n "$ADMIN_KEY" ]]; then
    SAFE_ADOPT_KEY="$(printf '%s' "$ADMIN_KEY" | tr -cd 'a-zA-Z0-9_-')"
    if [[ -n "$SAFE_ADOPT_KEY" ]]; then
      (cd "$INSTALL_DIR" && run_docker compose exec -T postgres psql -U newapi -d newapi -c "UPDATE users SET access_token = '${SAFE_ADOPT_KEY}' WHERE id = 1 AND (access_token IS NULL OR access_token = '');" </dev/null >/dev/null 2>&1 || true)
      (cd "$INSTALL_DIR" && run_docker compose exec -T redis redis-cli FLUSHDB </dev/null >/dev/null 2>&1 || true)
    fi
  fi
  # Optional non-destructive channel registration when Azure endpoint + admin key are supplied
  if [[ "$SKIP_INLINE_CHANNEL" != "true" && -n "$AZURE_ENDPOINT" && -n "$AZURE_API_KEY" && -n "$ADMIN_KEY" && "$DRY_RUN" != "true" ]]; then
    if [[ "$ENGINE" == "litellm" ]]; then
      log_step "Step 4/5 Syncing Azure Foundry deployment (${AZURE_MODEL}) to adopted LiteLLM via Admin API..."
      curl -s -X POST "http://127.0.0.1:${PORT}/model/new" \
        -H "Authorization: Bearer ${ADMIN_KEY}" \
        -H "Content-Type: application/json" \
        -d "{\"model_name\":\"${AZURE_MODEL}\",\"litellm_params\":{\"model\":\"azure/${AZURE_MODEL}\",\"api_base\":\"${AZURE_ENDPOINT}\",\"api_key\":\"${AZURE_API_KEY}\",\"api_version\":\"${AZURE_API_VERSION}\"}}" >/dev/null || true
    else
      log_step "Step 4/5 Syncing Azure Foundry deployment (${AZURE_MODEL}) to adopted NewAPI via Channel API..."
      curl -s -X POST "http://127.0.0.1:${PORT}/api/channel/" \
        -H "Authorization: Bearer ${ADMIN_KEY}" \
        -H "New-Api-User: 1" \
        -H "Content-Type: application/json" \
        -d "{\"mode\":\"single\",\"channel\":{\"name\":\"foundry-${AZURE_MODEL}\",\"type\":1,\"group\":\"default\",\"status\":1,\"key\":\"${AZURE_API_KEY}\",\"base_url\":\"${AZURE_ENDPOINT%/v1}\",\"models\":\"${AZURE_MODEL}\"}}" >/dev/null || true
      curl -s -X POST "http://127.0.0.1:${PORT}/api/channel/fix" \
        -H "Authorization: Bearer ${ADMIN_KEY}" \
        -H "New-Api-User: 1" >/dev/null || true
    fi
  fi
  emit_json "adopted" "true" "Existing ${ENGINE} detected via ${DETECTION_SOURCE}; skipped duplicate installation and adopted cleanly."
  exit 0
fi

if [[ "$MODE" == "adopt-only" ]]; then
  emit_json "not_found" "true" "No existing ${ENGINE} detected and --mode=adopt-only was specified."
  exit 0
fi

# 4. Provision Mode (Absent in environment -> Build & Configure)
log_step "Step 3/5 No existing ${ENGINE} detected. Preparing production artifacts in ${INSTALL_DIR}..."
mkdir -p "$INSTALL_DIR"
chmod 700 "$INSTALL_DIR"

if [[ -f "${INSTALL_DIR}/gateway-credentials.env" ]]; then
  # Preserve existing DB/session secrets across idempotent re-runs so Postgres volumes stay consistent!
  EXISTING_DB_PASS="$(sed -n 's/^GATEWAY_DB_PASS=//p' "${INSTALL_DIR}/gateway-credentials.env" | head -n 1 || true)"
  EXISTING_SESSION_SECRET="$(sed -n 's/^GATEWAY_SESSION_SECRET=//p' "${INSTALL_DIR}/gateway-credentials.env" | head -n 1 || true)"
  EXISTING_NEWAPI_PASS="$(sed -n 's/^NEWAPI_ROOT_PASSWORD=//p' "${INSTALL_DIR}/gateway-credentials.env" | head -n 1 || true)"
  EXISTING_NEWAPI_CLIENT_KEY="$(sed -n 's/^NEWAPI_CLIENT_KEY=//p' "${INSTALL_DIR}/gateway-credentials.env" | head -n 1 || true)"
  EXISTING_ADMIN_KEY="$(sed -n 's/^GATEWAY_ADMIN_KEY=//p' "${INSTALL_DIR}/gateway-credentials.env" | head -n 1 || true)"
fi

if [[ -z "$ADMIN_KEY" ]]; then
  ADMIN_KEY="${EXISTING_ADMIN_KEY:-sk-fg-$(gen_secret)}"
fi
DB_PASS="${EXISTING_DB_PASS:-$(gen_secret)}"
SESSION_SECRET="${EXISTING_SESSION_SECRET:-$(gen_secret)}"
NEWAPI_ROOT_PASSWORD="${EXISTING_NEWAPI_PASS:-FgAdm_$(gen_secret | cut -c1-12)!9}"
# NewAPI /v1/* client tokens split on '-' after 'sk-', so generate 48 pure hex chars with ZERO internal hyphens!
NEWAPI_CLIENT_KEY="${EXISTING_NEWAPI_CLIENT_KEY:-sk-$(gen_secret)$(gen_secret | cut -c1-16)}"

# Write 0600 gateway-credentials.env FIRST so docker-compose.yml & litellm_config.yaml hold ZERO inline plaintext secrets!
cat > "${INSTALL_DIR}/gateway-credentials.env" <<EOF
GATEWAY_ENGINE=${ENGINE}
GATEWAY_PORT=${PORT}
GATEWAY_ADMIN_KEY=${ADMIN_KEY}
GATEWAY_DB_PASS=${DB_PASS}
GATEWAY_SESSION_SECRET=${SESSION_SECRET}
NEWAPI_ROOT_PASSWORD=${NEWAPI_ROOT_PASSWORD}
NEWAPI_CLIENT_KEY=${NEWAPI_CLIENT_KEY}
POSTGRES_PASSWORD=${DB_PASS}
LITELLM_MASTER_KEY=${ADMIN_KEY}
FG_BRIDGE_VIRTUAL_KEY=${AZURE_API_KEY}
AZURE_API_KEY=${AZURE_API_KEY}
AZURE_AD_TOKEN=${AZURE_AD_TOKEN}
WEBHOOK_URL=${CALLBACK_URL}
DATABASE_URL=postgresql://litellm:${DB_PASS}@postgres:5432/litellm
SQL_DSN=postgres://newapi:${DB_PASS}@postgres:5432/newapi?sslmode=disable
REDIS_CONN_STRING=redis://redis:6379
SESSION_SECRET=${SESSION_SECRET}
INITIAL_ROOT_TOKEN=${ADMIN_KEY}
EOF
chmod 600 "${INSTALL_DIR}/gateway-credentials.env"

if [[ "$ENGINE" == "litellm" ]]; then
  COMPOSE_PROJ="foundry-guard-litellm"
  PG_VOL="litellm_pgdata"
  if [[ "$PORT" != "4000" ]]; then
    COMPOSE_PROJ="foundry-guard-litellm-${PORT}"
    PG_VOL="litellm_pgdata_${PORT}"
  fi
  UPSTREAM_BASE="${AZURE_ENDPOINT:-http://host.docker.internal:8787/v1}"
  if [[ "$KEEP_EXISTING_CONFIG" != "true" || ! -f "${INSTALL_DIR}/litellm_config.yaml" ]]; then
    cat > "${INSTALL_DIR}/litellm_config.yaml" <<EOF
model_list:
  - model_name: ${AZURE_MODEL}
    litellm_params:
      model: openai/${AZURE_MODEL}
      api_base: ${UPSTREAM_BASE}
      api_key: os.environ/AZURE_API_KEY

litellm_settings:
  drop_params: true
  cache: false
  set_verbose: false
$(if [[ -n "$CALLBACK_URL" ]]; then printf '  success_callback: ["webhook"]\n  failure_callback: ["webhook"]\n'; fi)

general_settings:
  master_key: os.environ/LITELLM_MASTER_KEY
  store_model_in_db: true
EOF
  fi
  chmod 600 "${INSTALL_DIR}/litellm_config.yaml"

  cat > "${INSTALL_DIR}/docker-compose.yml" <<EOF
name: ${COMPOSE_PROJ}
services:
  postgres:
    image: ${IMAGE_REGISTRY}postgres:16-alpine
    restart: unless-stopped
    env_file:
      - ./gateway-credentials.env
    environment:
      POSTGRES_DB: litellm
      POSTGRES_USER: litellm
    volumes:
      - ${PG_VOL}:/var/lib/postgresql/data
    logging:
      driver: json-file
      options:
        max-size: "50m"
        max-file: "3"
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U litellm"]
      interval: 5s
      timeout: 5s
      retries: 10

  redis:
    image: ${IMAGE_REGISTRY}redis:7-alpine
    restart: unless-stopped
    logging:
      driver: json-file
      options:
        max-size: "50m"
        max-file: "3"

  litellm:
    image: ${IMAGE_REGISTRY}ghcr.io/berriai/litellm:${LITELLM_IMAGE_TAG}
    restart: unless-stopped
    ports:
      - "$(if [[ "$BIND_HOST" == "0.0.0.0" ]]; then printf '%s:4000' "$PORT"; else printf '%s:%s:4000' "$BIND_HOST" "$PORT"; fi)"
    extra_hosts:
      - "host.docker.internal:host-gateway"
    env_file:
      - ./gateway-credentials.env
    # FG_BRIDGE_VIRTUAL_KEY: injected via ./gateway-credentials.env (0600, zero inline compose secrets)
    # AZURE_AD_TOKEN: injected via ./gateway-credentials.env (0600, zero inline compose secrets)
    environment:
      REDIS_HOST: redis
      REDIS_PORT: "6379"
    volumes:
      - ./litellm_config.yaml:/app/config.yaml:ro
    logging:
      driver: json-file
      options:
        max-size: "50m"
        max-file: "3"
    command: ["--config", "/app/config.yaml", "--port", "4000", "--num_workers", "${LITELLM_WORKERS:-2}"]
    depends_on:
      postgres:
        condition: service_healthy
      redis:
        condition: service_started

volumes:
  ${PG_VOL}:
EOF
  chmod 600 "${INSTALL_DIR}/docker-compose.yml"
else
  COMPOSE_PROJ="foundry-guard-newapi"
  PG_VOL="newapi_pgdata"
  DATA_VOL="newapi_data"
  if [[ "$PORT" != "3000" ]]; then
    COMPOSE_PROJ="foundry-guard-newapi-${PORT}"
    PG_VOL="newapi_pgdata_${PORT}"
    DATA_VOL="newapi_data_${PORT}"
  fi
  cat > "${INSTALL_DIR}/docker-compose.yml" <<EOF
name: ${COMPOSE_PROJ}
services:
  postgres:
    image: ${IMAGE_REGISTRY}postgres:16-alpine
    restart: unless-stopped
    env_file:
      - ./gateway-credentials.env
    environment:
      POSTGRES_DB: newapi
      POSTGRES_USER: newapi
    volumes:
      - ${PG_VOL}:/var/lib/postgresql/data
    logging:
      driver: json-file
      options:
        max-size: "50m"
        max-file: "3"
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U newapi"]
      interval: 5s
      timeout: 5s
      retries: 10

  redis:
    image: ${IMAGE_REGISTRY}redis:7-alpine
    restart: unless-stopped
    logging:
      driver: json-file
      options:
        max-size: "50m"
        max-file: "3"

  newapi:
    image: ${IMAGE_REGISTRY}calciumion/new-api:v0.11.4
    restart: unless-stopped
    ports:
      - "$(if [[ "$BIND_HOST" == "0.0.0.0" ]]; then printf '%s:3000' "$PORT"; else printf '%s:%s:3000' "$BIND_HOST" "$PORT"; fi)"
    extra_hosts:
      - "host.docker.internal:host-gateway"
    env_file:
      - ./gateway-credentials.env
    environment:
      TZ: UTC
    volumes:
      - ${DATA_VOL}:/data
    logging:
      driver: json-file
      options:
        max-size: "50m"
        max-file: "3"
    depends_on:
      postgres:
        condition: service_healthy
      redis:
        condition: service_started

volumes:
  ${PG_VOL}:
  ${DATA_VOL}:
EOF
  chmod 600 "${INSTALL_DIR}/docker-compose.yml"
fi

if [[ "$DRY_RUN" == "true" ]]; then
  log_step "Step 4/5 Dry-run enabled: manifests written to ${INSTALL_DIR} without starting containers."
  emit_json "dry_run_prepared" "false" "Generated ${ENGINE} compose & config manifests in ${INSTALL_DIR} (dry-run)."
  exit 0
fi

# Install Docker automatically on Ubuntu/Debian or CentOS/RHEL/Rocky if missing (strictly redirect stdout >&2 so --json-only stays pure JSON!)
if [[ "$DOCKER_RUNNING" != "true" && "$OS_FAMILY" == "linux" ]]; then
  if [[ "$(id -u)" -ne 0 ]] && ! sudo -n true >/dev/null 2>&1; then
    emit_json "manifests_ready_sudo_required" "false" "Docker not running and passwordless sudo unavailable; generated hardened manifests in ${INSTALL_DIR} ready for ops execution."
    exit 0
  fi
  if command -v apt-get >/dev/null 2>&1; then
    log_step "Step 4/5 Installing Docker Engine on Ubuntu/Debian..."
    sudo -n env DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a apt-get update -qq </dev/null >&2
    sudo -n env DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a apt-get install -y -qq ca-certificates curl docker.io docker-compose-v2 </dev/null >&2
    sudo -n systemctl enable --now docker </dev/null >&2
    sudo -n usermod -aG docker "${SUDO_USER:-$(id -un)}" </dev/null >&2 2>/dev/null || true
    DOCKER_RUNNING="true"
  elif command -v dnf >/dev/null 2>&1; then
    log_step "Step 4/5 Installing Docker Engine on CentOS/RHEL/Rocky via dnf..."
    sudo -n dnf -y install dnf-plugins-core ca-certificates curl </dev/null >&2
    sudo -n dnf config-manager --add-repo https://download.docker.com/linux/centos/docker-ce.repo </dev/null >&2 || true
    sudo -n dnf -y install docker-ce docker-ce-cli containerd.io docker-compose-plugin </dev/null >&2
    sudo -n systemctl enable --now docker </dev/null >&2
    sudo -n usermod -aG docker "${SUDO_USER:-$(id -un)}" </dev/null >&2 2>/dev/null || true
    DOCKER_RUNNING="true"
  elif command -v yum >/dev/null 2>&1; then
    log_step "Step 4/5 Installing Docker Engine on CentOS/RHEL via yum..."
    sudo -n yum install -y yum-utils ca-certificates curl </dev/null >&2
    sudo -n yum-config-manager --add-repo https://download.docker.com/linux/centos/docker-ce.repo </dev/null >&2 || true
    sudo -n yum install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin </dev/null >&2
    sudo -n systemctl enable --now docker </dev/null >&2
    sudo -n usermod -aG docker "${SUDO_USER:-$(id -un)}" </dev/null >&2 2>/dev/null || true
    DOCKER_RUNNING="true"
  fi
  if docker info >/dev/null 2>&1; then
    DOCKER_PREFIX=(docker)
  else
    DOCKER_PREFIX=(sudo -n docker)
  fi
fi

if [[ "$DOCKER_RUNNING" == "true" ]]; then
  ensure_linux_imds_shield
  log_step "Step 4/5 Starting ${ENGINE} stack via Docker Compose..."
  (cd "$INSTALL_DIR" && run_docker compose up -d </dev/null >&2)
  log_step "Step 5/5 Verifying ${ENGINE} readiness on port ${PORT}..."
  HEALTH_PATH="/health/liveliness"
  [[ "$ENGINE" == "newapi" ]] && HEALTH_PATH="/api/status"
  for _ in $(seq 1 90); do
    if curl -sf "http://127.0.0.1:${PORT}${HEALTH_PATH}" >/dev/null 2>&1; then
      break
    fi
    sleep 1
  done
  if [[ "$ENGINE" == "litellm" ]]; then
    # Ensure LiteLLM Postgres has default_user_id so /ui Web login with admin + LITELLM_MASTER_KEY succeeds immediately!
    curl -sS -X POST "http://127.0.0.1:${PORT}/user/new" \
      -H "Authorization: Bearer ${ADMIN_KEY}" \
      -H "Content-Type: application/json" \
      -d '{"user_id":"default_user_id","user_role":"proxy_admin"}' >/dev/null 2>&1 || true
  fi
  if [[ "$ENGINE" == "newapi" ]]; then
    # Auto-complete NewAPI first-boot setup, wire root access_token AND auto-create a ready-to-call sk-... client token!
    SETUP_BODY="$(curl -sf "http://127.0.0.1:${PORT}/api/setup" 2>/dev/null || true)"
    if [[ "$SETUP_BODY" == *"\"status\":false"* ]]; then
      curl -sf -X POST "http://127.0.0.1:${PORT}/api/setup" \
        -H "Content-Type: application/json" \
        -d "{\"username\":\"root\",\"password\":\"${NEWAPI_ROOT_PASSWORD}\",\"confirmPassword\":\"${NEWAPI_ROOT_PASSWORD}\",\"SelfUseModeEnabled\":true,\"DemoSiteEnabled\":false}" >/dev/null 2>&1 || true
    else
      # When INITIAL_ROOT_TOKEN auto-initialized user_id=1 with factory password '123456', immediately upgrade it to NEWAPI_ROOT_PASSWORD!
      COOKIE_JAR_TMP="$(mktemp)"
      if curl -sf -c "$COOKIE_JAR_TMP" -X POST "http://127.0.0.1:${PORT}/api/user/login" \
        -H "Content-Type: application/json" \
        -d '{"username":"root","password":"123456"}' 2>/dev/null | grep -q '"success":true'; then
        curl -sf -b "$COOKIE_JAR_TMP" -X PUT "http://127.0.0.1:${PORT}/api/user/self" \
          -H "New-Api-User: 1" \
          -H "Content-Type: application/json" \
          -d "{\"id\":1,\"username\":\"root\",\"password\":\"${NEWAPI_ROOT_PASSWORD}\",\"original_password\":\"123456\"}" >/dev/null 2>&1 || true
      fi
      rm -f "$COOKIE_JAR_TMP"
    fi
    SAFE_ADMIN_KEY="$(printf '%s' "$ADMIN_KEY" | tr -cd 'a-zA-Z0-9_-')"
    RAW_CLIENT_TOKEN="$(printf '%s' "${NEWAPI_CLIENT_KEY#sk-}" | tr -cd 'a-zA-Z0-9')"
    if [[ -n "$SAFE_ADMIN_KEY" ]]; then
      (cd "$INSTALL_DIR" && run_docker compose exec -T postgres psql -U newapi -d newapi -c "UPDATE users SET access_token = '${SAFE_ADMIN_KEY}' WHERE id = 1 AND (access_token IS NULL OR access_token = '');" </dev/null >/dev/null 2>&1 || true)
      if [[ -n "$RAW_CLIENT_TOKEN" ]]; then
        (cd "$INSTALL_DIR" && run_docker compose exec -T postgres psql -U newapi -d newapi -c "INSERT INTO tokens (user_id, key, status, name, created_time, accessed_time, expired_time, remain_quota, unlimited_quota, used_quota, model_limits_enabled, model_limits, allow_ips, \"group\") SELECT 1, '${RAW_CLIENT_TOKEN}', 1, 'foundry-guard-client', EXTRACT(EPOCH FROM NOW())::bigint, EXTRACT(EPOCH FROM NOW())::bigint, -1, 50000000, true, 0, false, '', '', 'default' WHERE NOT EXISTS (SELECT 1 FROM tokens WHERE name = 'foundry-guard-client');" </dev/null >/dev/null 2>&1 || true)
      fi
      (cd "$INSTALL_DIR" && run_docker compose exec -T redis redis-cli FLUSHDB </dev/null >/dev/null 2>&1 || true)
    fi
  fi
  if [[ "$SKIP_INLINE_CHANNEL" != "true" && "$ENGINE" == "newapi" && -n "$AZURE_ENDPOINT" && -n "$AZURE_API_KEY" ]]; then
    curl -s -X POST "http://127.0.0.1:${PORT}/api/channel/" \
      -H "Authorization: Bearer ${ADMIN_KEY}" \
      -H "New-Api-User: 1" \
      -H "Content-Type: application/json" \
      -d "{\"mode\":\"single\",\"channel\":{\"name\":\"foundry-guard-bridge\",\"type\":1,\"group\":\"default\",\"status\":1,\"key\":\"${AZURE_API_KEY}\",\"base_url\":\"${AZURE_ENDPOINT%/v1}\",\"models\":\"${AZURE_MODEL}\"}}" >/dev/null || true
    curl -s -X POST "http://127.0.0.1:${PORT}/api/channel/fix" \
      -H "Authorization: Bearer ${ADMIN_KEY}" \
      -H "New-Api-User: 1" >/dev/null || true
  fi
  emit_json "provisioned" "false" "Successfully provisioned ${ENGINE} stack on port ${PORT}."
  exit 0
fi

# macOS native fallback for LiteLLM via uv/pipx if Docker Desktop is not running
if [[ "$OS_FAMILY" == "macos" && "$ENGINE" == "litellm" && "$UV_AVAILABLE" == "true" ]]; then
  log_step "Step 4/5 Docker not running on macOS; starting native LiteLLM via uv tool..."
  # Pinned to the same release as the compose image (LITELLM_VERSION) and bound to BIND_HOST (loopback by default).
  nohup uvx --from "litellm[proxy]==${LITELLM_VERSION}" litellm --config "${INSTALL_DIR}/litellm_config.yaml" --host "${BIND_HOST}" --port "${PORT}" > "${INSTALL_DIR}/litellm.log" 2>&1 &
  sleep 2
  emit_json "provisioned_native" "false" "Started native LiteLLM ${LITELLM_VERSION} proxy via uvx on macOS ${BIND_HOST}:${PORT}."
  exit 0
fi

emit_json "manifests_ready" "false" "Docker daemon is not running; manifests generated in ${INSTALL_DIR}. Start Docker and run docker compose up -d."
