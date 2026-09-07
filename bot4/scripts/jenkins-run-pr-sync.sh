#!/usr/bin/env bash
set -Eeuo pipefail

# Run Bot4 from a Jenkins job. It processes one GitCode open-PR webhook payload
# directly on the Jenkins node.

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PYTHON_BIN="${PYTHON_BIN:-python}"
TMP_DIR=""

log() {
  printf '[jenkins-bot4] %s\n' "$*" >&2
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
  export PYTHONPATH="${ROOT}/bot4:${ROOT}/bot1:${ROOT}/bot3:${ROOT}:${ROOT}/GitCode-API${PYTHONPATH:+:${PYTHONPATH}}"
  if [[ -z "${ENV_FILE:-}" && -f "${ROOT}/bot4/bot4.env" ]]; then
    export ENV_FILE="${ROOT}/bot4/bot4.env"
  fi
  if [[ -n "${ENV_FILE:-}" && ! -f "${ENV_FILE:-}" ]]; then
    die "ENV_FILE does not exist: $ENV_FILE"
  fi
  : "${OPENJIUWEN_SYNC_DATA_ROOT:=${WORKSPACE:-$ROOT}/.openjiuwen-sync-data}"
  : "${BOT4_DATA_DIR:=${OPENJIUWEN_SYNC_DATA_ROOT}/bot4}"
  : "${BOT1_STATE_FILE:=${OPENJIUWEN_SYNC_DATA_ROOT}/bot1/bot1-state.json}"
  : "${BOT3_STATE_FILE:=${OPENJIUWEN_SYNC_DATA_ROOT}/bot3/bot3-issue-state.json}"
  : "${BOT0_STATE_FILE:=${OPENJIUWEN_SYNC_DATA_ROOT}/bot0/bot0-state.json}"
  export OPENJIUWEN_SYNC_DATA_ROOT BOT4_DATA_DIR BOT1_STATE_FILE BOT3_STATE_FILE BOT0_STATE_FILE
  mkdir -p "$BOT4_DATA_DIR"

  local payload_file=""
  payload_file="$(payload_file_from_env "$TMP_DIR/webhook.json" || true)"
  [[ -n "$payload_file" ]] || die "WEBHOOK_PAYLOAD_FILE, WEBHOOK_PAYLOAD, GITHUB_EVENT_PATH or payload is required"

  log "handle GitCode open PR webhook"
  exec "$PYTHON_BIN" -m bot4_pr_sync handle "$payload_file"
}

main "$@"
