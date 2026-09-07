#!/usr/bin/env bash
set -Eeuo pipefail

# Run Bot3 from a Jenkins job. It processes one GitCode/GitHub issue webhook
# payload directly on the Jenkins node.

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PYTHON_BIN="${PYTHON_BIN:-python}"
TMP_DIR=""

log() {
  printf '[jenkins-bot3] %s\n' "$*" >&2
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
  export PYTHONPATH="${ROOT}/bot3:${ROOT}/bot1:${ROOT}/bot4:${ROOT}:${ROOT}/GitCode-API${PYTHONPATH:+:${PYTHONPATH}}"
  if [[ -z "${ENV_FILE:-}" && -f "${ROOT}/bot3/bot3.env" ]]; then
    export ENV_FILE="${ROOT}/bot3/bot3.env"
  fi
  if [[ -n "${ENV_FILE:-}" && ! -f "${ENV_FILE:-}" ]]; then
    die "ENV_FILE does not exist: $ENV_FILE"
  fi
  : "${OPENJIUWEN_SYNC_DATA_ROOT:=${WORKSPACE:-$ROOT}/.openjiuwen-sync-data}"
  : "${BOT3_DATA_DIR:=${OPENJIUWEN_SYNC_DATA_ROOT}/bot3}"
  : "${BOT1_STATE_FILE:=${OPENJIUWEN_SYNC_DATA_ROOT}/bot1/bot1-state.json}"
  : "${BOT4_STATE_FILE:=${OPENJIUWEN_SYNC_DATA_ROOT}/bot4/bot4-pr-state.json}"
  : "${BOT0_STATE_FILE:=${OPENJIUWEN_SYNC_DATA_ROOT}/bot0/bot0-state.json}"
  export OPENJIUWEN_SYNC_DATA_ROOT BOT3_DATA_DIR BOT1_STATE_FILE BOT4_STATE_FILE BOT0_STATE_FILE
  mkdir -p "$BOT3_DATA_DIR"

  local payload_file=""
  payload_file="$(payload_file_from_env "$TMP_DIR/webhook.json" || true)"
  [[ -n "$payload_file" ]] || die "WEBHOOK_PAYLOAD_FILE, WEBHOOK_PAYLOAD, GITHUB_EVENT_PATH or payload is required"

  local source="${BOT3_WEBHOOK_SOURCE:-auto}"
  local event_name="${GITHUB_EVENT_NAME:-${X_GITHUB_EVENT:-}}"
  log "handle issue webhook source=$source event=${event_name:-auto}"
  exec "$PYTHON_BIN" -m bot3_issue_sync handle "$payload_file" \
    --source "$source" \
    --github-event "$event_name"
}

main "$@"
