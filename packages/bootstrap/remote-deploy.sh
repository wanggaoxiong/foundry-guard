#!/usr/bin/env bash
# Agentless SSH wrapper to run idempotent LiteLLM / NewAPI bootstrap on remote Ubuntu or macOS hosts.
set -euo pipefail

TARGET_HOST=""
SSH_PORT="22"
SSH_KEY=""
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

usage() {
  cat <<'EOF'
Usage:
  remote-deploy.sh --host user@hostname [--ssh-port 22] [--ssh-key ~/.ssh/id_ed25519] -- [bootstrap-gateway options]
EOF
}

BOOTSTRAP_ARGS=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --host) TARGET_HOST="$2"; shift 2 ;;
    --ssh-port) SSH_PORT="$2"; shift 2 ;;
    --ssh-key) SSH_KEY="$2"; shift 2 ;;
    --) shift; BOOTSTRAP_ARGS=("$@"); break ;;
    -h|--help) usage; exit 0 ;;
    *) BOOTSTRAP_ARGS+=("$1"); shift ;;
  esac
done

if [[ -z "$TARGET_HOST" ]]; then
  echo "Missing --host <user@ip>" >&2
  usage
  exit 1
fi

if [[ ! "$TARGET_HOST" =~ ^[A-Za-z0-9._-]+(@[A-Za-z0-9._-]+)?$ ]] || [[ "$TARGET_HOST" == -* ]]; then
  echo "Invalid --host format (refusing potential SSH option injection): $TARGET_HOST" >&2
  exit 1
fi

if [[ ! "$SSH_PORT" =~ ^[0-9]+$ ]]; then
  echo "Invalid --ssh-port: $SSH_PORT" >&2
  exit 1
fi

SSH_OPTS=(-p "$SSH_PORT" -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=10)
if [[ -n "$SSH_KEY" ]]; then
  if [[ "$SSH_KEY" == -* ]]; then
    echo "Invalid --ssh-key path" >&2
    exit 1
  fi
  SSH_OPTS+=(-i "$SSH_KEY")
fi

# Safely escape non-secret CLI arguments and pass sensitive env vars via stdin stream so zero secrets appear in remote `ps aux`!
SAFE_ARGS_STR=""
for arg in "${BOOTSTRAP_ARGS[@]}"; do
  SAFE_ARGS_STR+=" $(printf '%q' "$arg")"
done

{
  printf 'export FG_BOOTSTRAP_ADMIN_KEY=%q\n' "${FG_BOOTSTRAP_ADMIN_KEY:-}"
  printf 'export FG_BOOTSTRAP_AZURE_API_KEY=%q\n' "${FG_BOOTSTRAP_AZURE_API_KEY:-}"
  printf 'export FG_BOOTSTRAP_AD_TOKEN=%q\n' "${FG_BOOTSTRAP_AD_TOKEN:-}"
  cat "${SCRIPT_DIR}/bootstrap-gateway.sh"
} | ssh "${SSH_OPTS[@]}" -- "$TARGET_HOST" "bash -s --${SAFE_ARGS_STR}"
