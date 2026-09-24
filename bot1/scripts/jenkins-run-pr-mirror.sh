#!/usr/bin/env bash
set -Eeuo pipefail

# Run Bot1 from a Jenkins job. Jenkins is expected to be the only machine with
# outbound access to GitHub/GitCode, so this script does not start any service.

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PYTHON_BIN="${PYTHON_BIN:-python}"
TMP_DIR=""

log() {
  printf '[jenkins-bot1] %s\n' "$*" >&2
}

die() {
  log "ERROR: $*"
  exit 1
}

ensure_config_file() {
  if [[ -n "${ENV_FILE:-}" && ! -f "${ENV_FILE:-}" ]]; then
    die "ENV_FILE does not exist: $ENV_FILE"
  fi
}

ensure_mirror_config() {
  local github_repo="$1"
  if [[ -n "${ENV_FILE:-}" ]]; then
    return
  fi
  if [[ -n "${BOT_MIRROR_MAP:-}" ]]; then
    return
  fi
  if [[ -n "${GITCODE_OWNER:-}" && -n "${GITCODE_REPO:-}" ]]; then
    return
  fi
  if [[ -n "${github_repo:-}" && "${GITCODE_REPO:-}" == */* ]]; then
    export BOT_MIRROR_MAP="${github_repo}:${GITCODE_REPO}"
    log "derived BOT_MIRROR_MAP=$BOT_MIRROR_MAP"
    return
  fi
  die "missing mirror target. Create bot1/bot1.env with BOT_MIRROR_MAP, or set BOT_MIRROR_MAP='${github_repo:-github_owner/repo}:gitcode_owner/repo' in Jenkins"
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

load_payload_env() {
  local file="$1"
  [[ -n "$file" && -f "$file" ]] || return 0
  local env_file="$TMP_DIR/payload.env"
  "$PYTHON_BIN" - "$file" >"$env_file" <<'PY'
import json
import shlex
import sys

with open(sys.argv[1], "r", encoding="utf-8") as fh:
    payload = json.load(fh)

def emit(key, value):
    print(f"{key}={shlex.quote(str(value or ''))}")

action = payload.get("action", "")
emit("PAYLOAD_ACTION", action)

if isinstance(payload.get("pull_request"), dict):
    pr = payload["pull_request"]
    repo = (pr.get("base") or {}).get("repo") or payload.get("repository") or {}
    emit("PAYLOAD_KIND", "pull_request")
    emit("PAYLOAD_IS_PR", "1")
    emit("PAYLOAD_GITHUB_REPO", repo.get("full_name", ""))
    emit("PAYLOAD_GITHUB_PR", pr.get("number", ""))
elif isinstance(payload.get("issue"), dict) and isinstance(payload.get("comment"), dict):
    issue = payload["issue"]
    repo = payload.get("repository") or {}
    emit("PAYLOAD_KIND", "issue_comment")
    emit("PAYLOAD_IS_PR", "1" if isinstance(issue.get("pull_request"), dict) else "")
    emit("PAYLOAD_GITHUB_REPO", repo.get("full_name", ""))
    emit("PAYLOAD_GITHUB_PR", issue.get("number", ""))
    emit("PAYLOAD_COMMENT_BODY", (payload.get("comment") or {}).get("body", ""))
else:
    emit("PAYLOAD_KIND", "")
    emit("PAYLOAD_IS_PR", "")
PY
  # shellcheck disable=SC1090
  source "$env_file"
}

main() {
  TMP_DIR="$(mktemp -d)"
  export PYTHONPATH="${ROOT}/bot1:${ROOT}:${ROOT}/GitCode-API${PYTHONPATH:+:${PYTHONPATH}}"
  if [[ -z "${ENV_FILE:-}" && -f "${ROOT}/bot1/bot1.env" ]]; then
    export ENV_FILE="${ROOT}/bot1/bot1.env"
  fi
  ensure_config_file
  : "${OPENJIUWEN_SYNC_DATA_ROOT:=${WORKSPACE:-$ROOT}/.openjiuwen-sync-data}"
  : "${BOT1_DATA_DIR:=${OPENJIUWEN_SYNC_DATA_ROOT}/bot1}"
  export OPENJIUWEN_SYNC_DATA_ROOT BOT1_DATA_DIR
  mkdir -p "$BOT1_DATA_DIR"

  local payload_file=""
  payload_file="$(payload_file_from_env "$TMP_DIR/webhook.json" || true)"
  load_payload_env "$payload_file"

  local event_name="${GITHUB_EVENT_NAME:-${PAYLOAD_KIND:-${X_GITHUB_EVENT:-}}}"
  local action="${ACTION:-${PAYLOAD_ACTION:-${BOT1_JENKINS_ACTION:-synchronize}}}"
  local github_repo="${GITHUB_REPO:-${PAYLOAD_GITHUB_REPO:-${github_repo:-}}}"
  local github_pr="${GITHUB_PR:-${PAYLOAD_GITHUB_PR:-${CHANGE_ID:-${ghprbPullId:-}}}}"
  local delivery_id="${JENKINS_DELIVERY_ID:-${BUILD_TAG:-${BUILD_ID:-jenkins}}}"
  ensure_mirror_config "$github_repo"

  if [[ "$event_name" == "pull_request" && -n "$payload_file" ]]; then
    case "$action" in
      opened|synchronize|reopened|closed|edited|labeled|unlabeled)
        log "handle webhook payload action=$action repo=${github_repo:-unknown} pr=${github_pr:-unknown}"
        exec "$PYTHON_BIN" -m bot1_pr_mirror handle "$payload_file" --delivery-id "$delivery_id"
        ;;
      *)
        log "skip unsupported pull_request action=$action"
        exit 0
        ;;
    esac
  fi

  if [[ "$event_name" == "issue_comment" ]]; then
    if [[ "${PAYLOAD_IS_PR:-}" != "1" ]]; then
      log "skip issue_comment that is not on a PR"
      exit 0
    fi
    if [[ "${PAYLOAD_COMMENT_BODY:-}" != /retest && ! "${PAYLOAD_COMMENT_BODY:-}" =~ ^/retest[[:space:]] ]]; then
      log "skip issue_comment that is not /retest"
      exit 0
    fi
    action="synchronize"
  fi

  [[ -n "$github_repo" ]] || die "GITHUB_REPO is required when webhook payload is absent"
  [[ -n "$github_pr" ]] || die "GITHUB_PR or CHANGE_ID is required when webhook payload is absent"
  log "handle PR via GitHub API action=$action repo=$github_repo pr=$github_pr"
  exec "$PYTHON_BIN" -m bot1_pr_mirror handle-pr \
    --github-repo "$github_repo" \
    --github-pr "$github_pr" \
    --action "$action" \
    --delivery-id "$delivery_id"
}

main "$@"
