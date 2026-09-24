#!/usr/bin/env bash
set -Eeuo pipefail

# Run Bot0's one-shot branch mirror (GitHub -> GitCode) from a Jenkins job.
# Prefer GitHub `push` webhooks so every authoritative branch update is copied;
# `pull_request.closed` (merged) remains supported as an idempotent fallback.
#
# Required env (provided by the Jenkins GitHub plugin / webhook payload):
#   payload / WEBHOOK_PAYLOAD / WEBHOOK_PAYLOAD_FILE  — the pull_request event
# Optional:
#   GITHUB_REPO   — override repo parsed from the payload (e.g. manual runs)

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
  : "${OPENJIUWEN_SYNC_DATA_ROOT:=${WORKSPACE:-$ROOT}/.openjiuwen-sync-data}"
  : "${BOT0_DATA_DIR:=${OPENJIUWEN_SYNC_DATA_ROOT}/bot0}"
  export OPENJIUWEN_SYNC_DATA_ROOT BOT0_DATA_DIR
  mkdir -p "$BOT0_DATA_DIR"

  local payload_file=""
  payload_file="$(payload_file_from_env "$TMP_DIR/webhook.json" || true)"
  if [[ -z "$payload_file" ]]; then
    die "no webhook payload found (set payload/WEBHOOK_PAYLOAD/WEBHOOK_PAYLOAD_FILE)"
  fi

  local event_name action merged repo base_branch pr_number deleted ref
  event_name="${GITHUB_EVENT_NAME:-${GITHUB_EVENT:-${X_GITHUB_EVENT:-${HTTP_X_GITHUB_EVENT:-}}}}"
  if [[ -z "$event_name" ]]; then
    event_name="$($PYTHON_BIN -c 'import json,sys; d=json.load(open(sys.argv[1])); print("pull_request" if isinstance(d.get("pull_request"),dict) else ("push" if d.get("ref") else ""))' "$payload_file")"
  fi
  action="$($PYTHON_BIN -c 'import json,sys; d=json.load(open(sys.argv[1])); print(str(d.get("action") or ""))' "$payload_file")"
  merged="$($PYTHON_BIN -c 'import json,sys; d=json.load(open(sys.argv[1])); print("true" if ((d.get("pull_request") or {}).get("merged")) else "false")' "$payload_file")"
  repo="${GITHUB_REPO:-$($PYTHON_BIN -c 'import json,sys; d=json.load(open(sys.argv[1])); print(((d.get("repository") or {}).get("full_name")) or "")' "$payload_file")}"
  base_branch="$($PYTHON_BIN -c 'import json,sys; d=json.load(open(sys.argv[1])); print(((d.get("pull_request") or {}).get("base") or {}).get("ref") or "")' "$payload_file")"
  pr_number="$($PYTHON_BIN -c 'import json,sys; d=json.load(open(sys.argv[1])); print(((d.get("pull_request") or {}).get("number")) or 0)' "$payload_file")"
  ref="$($PYTHON_BIN -c 'import json,sys; d=json.load(open(sys.argv[1])); print(str(d.get("ref") or ""))' "$payload_file")"
  deleted="$($PYTHON_BIN -c 'import json,sys; d=json.load(open(sys.argv[1])); print("true" if d.get("deleted") else "false")' "$payload_file")"

  if [[ "$event_name" == "push" ]]; then
    if [[ "$deleted" == "true" || "$ref" != refs/heads/* ]]; then
      log "skip push ref=$ref deleted=$deleted"
      printf '{"ok": true, "action": "skipped", "reason": "non_branch_or_deleted_push"}\n'
      exit 0
    fi
    base_branch="${ref#refs/heads/}"
    [[ -n "$repo" ]] || die "could not resolve repository full_name from push payload"
    log "mirroring GitHub push $repo:$base_branch to GitCode"
    exec "$PYTHON_BIN" -m bot0_gitcode_sync sync-branch \
      --github-repo "$repo" \
      --branch "$base_branch"
  fi

  log "handle GitHub pull_request webhook action=$action merged=$merged repo=$repo pr=$pr_number base=$base_branch"

  if [[ "$event_name" != "pull_request" ]]; then
    log "skip unsupported GitHub event=$event_name"
    printf '{"ok": true, "action": "skipped", "reason": "unsupported_event"}\n'
    exit 0
  fi

  if [[ "$action" != "closed" ]]; then
    log "skip: only closed events carry the merge decision"
    printf '{"ok": true, "action": "skipped", "reason": "event_not_closed"}\n'
    exit 0
  fi
  if [[ "$merged" != "true" ]]; then
    log "skip: PR closed without merging (nothing to sync)"
    printf '{"ok": true, "action": "skipped", "reason": "closed_not_merged"}\n'
    exit 0
  fi
  if [[ -z "$repo" ]]; then
    die "could not resolve repository full_name from payload"
  fi

  log "mirroring exact GitHub SHA for $repo:$base_branch to GitCode"
  exec "$PYTHON_BIN" -m bot0_gitcode_sync sync-branch \
    --github-repo "$repo" \
    --branch "$base_branch"
}

main "$@"
