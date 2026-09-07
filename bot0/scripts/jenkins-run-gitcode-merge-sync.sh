#!/usr/bin/env bash
set -Eeuo pipefail

# Run Bot0 from a Jenkins job. Use this when Jenkins is the only node with
# outbound access to GitCode/GitHub; no long-running Bot0 service is started.

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PYTHON_BIN="${PYTHON_BIN:-python}"
TMP_DIR=""

log() {
  printf '[jenkins-bot0] %s\n' "$*" >&2
}

die() {
  log "ERROR: $*"
  exit 1
}

cleanup() {
  if [[ -n "$TMP_DIR" && -d "$TMP_DIR" ]]; then
    rm -rf "$TMP_DIR"
  fi
}
trap cleanup EXIT

payload_file_from_env() {
  local target="$1"
  if [[ -n "${WEBHOOK_PAYLOAD_FILE:-}" && -f "${WEBHOOK_PAYLOAD_FILE:-}" ]]; then
    printf '%s\n' "$WEBHOOK_PAYLOAD_FILE"
    return
  fi
  if [[ -n "${GITHUB_EVENT_PATH:-}" && -f "${GITHUB_EVENT_PATH:-}" ]]; then
    printf '%s\n' "$GITHUB_EVENT_PATH"
    return
  fi
  if [[ -n "${WEBHOOK_PAYLOAD:-}" ]]; then
    printf '%s' "$WEBHOOK_PAYLOAD" >"$target"
    printf '%s\n' "$target"
    return
  fi
  if [[ -n "${payload:-}" ]]; then
    printf '%s' "$payload" >"$target"
    printf '%s\n' "$target"
    return
  fi
}

main() {
  TMP_DIR="$(mktemp -d)"
  export PYTHONPATH="${ROOT}/bot0:${ROOT}:${ROOT}/GitCode-API${PYTHONPATH:+:${PYTHONPATH}}"
  if [[ -z "${ENV_FILE:-}" && -f "${ROOT}/bot0/bot0.env" ]]; then
    export ENV_FILE="${ROOT}/bot0/bot0.env"
  fi
  if [[ -n "${ENV_FILE:-}" && ! -f "${ENV_FILE:-}" ]]; then
    die "ENV_FILE does not exist: $ENV_FILE"
  fi
  : "${OPENJIUWEN_SYNC_DATA_ROOT:=${WORKSPACE:-$ROOT}/.openjiuwen-sync-data}"
  : "${BOT0_DATA_DIR:=${OPENJIUWEN_SYNC_DATA_ROOT}/bot0}"
  export OPENJIUWEN_SYNC_DATA_ROOT BOT0_DATA_DIR
  mkdir -p "$BOT0_DATA_DIR"

  local payload_file=""
  payload_file="$(payload_file_from_env "$TMP_DIR/webhook.json" || true)"
  if [[ -n "$payload_file" ]]; then
    local delivery_id="${JENKINS_DELIVERY_ID:-${BUILD_TAG:-${BUILD_ID:-jenkins}}}"
    log "handle GitCode merge webhook payload"
    exec "$PYTHON_BIN" -m bot0_gitcode_sync handle "$payload_file" --delivery-id "$delivery_id"
  fi

  log "no webhook payload found; run one merged-MR scan"
  exec "$PYTHON_BIN" -m bot0_gitcode_sync poll-once
}

main "$@"
