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

SSH_OPTS=(-p "$SSH_PORT" -o StrictHostKeyChecking=accept-new -o ConnectTimeout=10)
if [[ -n "$SSH_KEY" ]]; then
  SSH_OPTS+=(-i "$SSH_KEY")
fi

ssh "${SSH_OPTS[@]}" "$TARGET_HOST" "bash -s -- ${BOOTSTRAP_ARGS[*]}" < "${SCRIPT_DIR}/bootstrap-gateway.sh"
