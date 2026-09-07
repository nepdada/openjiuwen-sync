#!/usr/bin/env bash
set -Eeuo pipefail

# Run Bot2 from a Jenkins job. For GitCode MR/comment/CI webhooks this tries to
# target one MR; otherwise it falls back to a single full scan.

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PYTHON_BIN="${PYTHON_BIN:-python}"
TMP_DIR=""

log() {
  printf '[jenkins-bot2] %s\n' "$*" >&2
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

extract_gitcode_pr() {
  local file="$1"
  [[ -n "$file" && -f "$file" ]] || return 0
  "$PYTHON_BIN" - "$file" <<'PY'
import json
import sys

with open(sys.argv[1], "r", encoding="utf-8") as fh:
    payload = json.load(fh)

mr = payload.get("merge_request")
if not isinstance(mr, dict):
    attrs = payload.get("object_attributes")
    if isinstance(attrs, dict) and isinstance(attrs.get("merge_request"), dict):
        mr = attrs["merge_request"]

number = ""
if isinstance(mr, dict):
    number = mr.get("iid") or mr.get("number") or ""
if not number and isinstance(payload.get("pull_request"), dict):
    number = payload["pull_request"].get("number") or ""
print(number or "")
PY
}

main() {
  TMP_DIR="$(mktemp -d)"
  export PYTHONPATH="${ROOT}/bot2:${ROOT}/bot1:${ROOT}/bot4:${ROOT}:${ROOT}/GitCode-API${PYTHONPATH:+:${PYTHONPATH}}"
  if [[ -z "${ENV_FILE:-}" && -f "${ROOT}/bot2/bot2.env" ]]; then
    export ENV_FILE="${ROOT}/bot2/bot2.env"
  fi
  if [[ -n "${ENV_FILE:-}" && ! -f "${ENV_FILE:-}" ]]; then
    echo "[jenkins-bot2] ERROR: ENV_FILE does not exist: $ENV_FILE" >&2
    exit 1
  fi
  : "${OPENJIUWEN_SYNC_DATA_ROOT:=${WORKSPACE:-$ROOT}/.openjiuwen-sync-data}"
  : "${BOT1_DATA_DIR:=${OPENJIUWEN_SYNC_DATA_ROOT}/bot1}"
  : "${BOT2_DATA_DIR:=${OPENJIUWEN_SYNC_DATA_ROOT}/bot2}"
  : "${BOT1_STATE_FILE:=${BOT1_DATA_DIR}/bot1-state.json}"
  : "${BOT2_STATE_FILE:=${BOT2_DATA_DIR}/bot2-state.json}"
  export OPENJIUWEN_SYNC_DATA_ROOT BOT1_DATA_DIR BOT2_DATA_DIR BOT1_STATE_FILE BOT2_STATE_FILE
  mkdir -p "$BOT1_DATA_DIR" "$BOT2_DATA_DIR"

  local payload_file=""
  payload_file="$(payload_file_from_env "$TMP_DIR/webhook.json" || true)"
  if [[ -n "$payload_file" ]]; then
    local source="${BOT2_WEBHOOK_SOURCE:-auto}"
    local github_event="${GITHUB_EVENT_NAME:-${GITHUB_EVENT:-${X_GITHUB_EVENT:-${HTTP_X_GITHUB_EVENT:-}}}}"
    log "handle webhook source=$source event=${github_event:-auto}"
    exec "$PYTHON_BIN" -m bot2_ci_writeback handle "$payload_file" \
      --source "$source" \
      --github-event "$github_event"
  fi

  local gitcode_pr="${GITCODE_PR:-${GITCODE_MR:-}}"
  if [[ -z "$gitcode_pr" ]]; then
    gitcode_pr="$(extract_gitcode_pr "$payload_file" || true)"
  fi

  if [[ -n "$gitcode_pr" ]]; then
    log "run one GitCode PR scan gitcode_pr=$gitcode_pr"
    exec "$PYTHON_BIN" -m bot2_ci_writeback once --gitcode-pr "$gitcode_pr"
  fi

  log "run one full scan"
  exec "$PYTHON_BIN" -m bot2_ci_writeback once
}

main "$@"
