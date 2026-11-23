#!/usr/bin/env bash
# Entra ID STS Short-Lived Access Token Auto-Renewer for Azure Foundry
# Periodically fetches a scoped token (https://cognitiveservices.azure.com) before expiry (default 45m)
# and updates shell / macOS launchctl / target env file atomically.

set -euo pipefail

INTERVAL_MINUTES="${INTERVAL_MINUTES:-45}"
RESOURCE_SCOPE="https://cognitiveservices.azure.com"
OUTPUT_ENV_FILE="${HOME}/.foundry-guard/entra-foundry-token.env"
ONCE="false"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --interval-minutes) INTERVAL_MINUTES="$2"; shift 2 ;;
    --env-file) OUTPUT_ENV_FILE="$2"; shift 2 ;;
    --once) ONCE="true"; shift ;;
    *) echo "Unknown arg: $1" >&2; exit 1 ;;
  esac
done

mkdir -p "$(dirname "$OUTPUT_ENV_FILE")"
chmod 700 "$(dirname "$OUTPUT_ENV_FILE")"

refresh_token() {
  local token_json access_token expires_on tmp_file
  token_json="$(az account get-access-token --resource "$RESOURCE_SCOPE" --output json)"
  access_token="$(python3 -c 'import json,sys; d=json.loads(sys.stdin.read()); print(d["accessToken"])' <<< "$token_json")"
  expires_on="$(python3 -c 'import json,sys; d=json.loads(sys.stdin.read()); print(d.get("expiresOn","unknown"))' <<< "$token_json")"

  tmp_file="$(mktemp)"
  cat > "$tmp_file" <<EOF
AZURE_OPENAI_AD_TOKEN="${access_token}"
AZURE_API_KEY="${access_token}"
AZURE_TOKEN_EXPIRES_ON="${expires_on}"
EOF
  chmod 600 "$tmp_file"
  mv "$tmp_file" "$OUTPUT_ENV_FILE"

  if [[ "$(uname -s)" == "Darwin" ]] && command -v launchctl >/dev/null 2>&1; then
    launchctl setenv AZURE_API_KEY "$access_token" || true
  fi
  printf '[foundry-entra-token] Refreshed Entra ID STS token (expires: %s)\n' "$expires_on"
}

if [[ "$ONCE" == "true" ]]; then
  refresh_token
  exit 0
fi

while true; do
  refresh_token
  sleep "$((INTERVAL_MINUTES * 60))"
done
