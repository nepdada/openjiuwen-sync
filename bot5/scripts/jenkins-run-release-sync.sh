#!/usr/bin/env bash
set -Eeuo pipefail

# Run Bot5 release sync from a Jenkins job. Bot5 is already one-shot; this
# wrapper only supplies Jenkins-friendly env/data defaults.

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PYTHON_BIN="${PYTHON_BIN:-python}"

log() {
  printf '[jenkins-bot5] %s\n' "$*" >&2
}

die() {
  log "ERROR: $*"
  exit 1
}

main() {
  export PYTHONPATH="${ROOT}/bot5:${ROOT}/bot1:${ROOT}/bot3:${ROOT}/bot4:${ROOT}:${ROOT}/GitCode-API${PYTHONPATH:+:${PYTHONPATH}}"
  if [[ -z "${ENV_FILE:-}" && -f "${ROOT}/bot5/bot5.env" ]]; then
    export ENV_FILE="${ROOT}/bot5/bot5.env"
  fi
  if [[ -n "${ENV_FILE:-}" && ! -f "${ENV_FILE:-}" ]]; then
    die "ENV_FILE does not exist: $ENV_FILE"
  fi
  : "${OPENJIUWEN_SYNC_DATA_ROOT:=${WORKSPACE:-$ROOT}/.openjiuwen-sync-data}"
  : "${BOT5_TMP_DIR:=${OPENJIUWEN_SYNC_DATA_ROOT}/bot5/tmp-assets}"
  : "${BOT1_STATE_FILE:=${OPENJIUWEN_SYNC_DATA_ROOT}/bot1/bot1-state.json}"
  : "${BOT3_STATE_FILE:=${OPENJIUWEN_SYNC_DATA_ROOT}/bot3/bot3-issue-state.json}"
  : "${BOT4_STATE_FILE:=${OPENJIUWEN_SYNC_DATA_ROOT}/bot4/bot4-pr-state.json}"
  export OPENJIUWEN_SYNC_DATA_ROOT BOT5_TMP_DIR BOT1_STATE_FILE BOT3_STATE_FILE BOT4_STATE_FILE
  mkdir -p "$BOT5_TMP_DIR"

  log "run release sync"
  exec "$PYTHON_BIN" -m bot5_release_sync
}

main "$@"
