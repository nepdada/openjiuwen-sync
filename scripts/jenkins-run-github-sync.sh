#!/usr/bin/env bash
set -Eeuo pipefail

# Single Jenkins entrypoint for the GitHub-authoritative sync pipeline.
# It accepts only GitHub webhook payloads and dispatches one-shot workers.

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PYTHON_BIN="${PYTHON_BIN:-python}"
TMP_DIR=""

log() {
  printf '[jenkins-github-sync] %s\n' "$*" >&2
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

normalize_payload() {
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

payload_value() {
  local file="$1"
  local expression="$2"
  "$PYTHON_BIN" -c "import json,sys; d=json.load(open(sys.argv[1], encoding='utf-8')); print($expression)" "$file"
}

main() {
  TMP_DIR="$(mktemp -d)"
  local payload_file
  payload_file="$(normalize_payload "$TMP_DIR/webhook.json" || true)"
  [[ -n "$payload_file" ]] || die "GitHub webhook payload is required"
  export WEBHOOK_PAYLOAD_FILE="$payload_file"

  local event_name
  event_name="${GITHUB_EVENT_NAME:-${GITHUB_EVENT:-${X_GITHUB_EVENT:-${HTTP_X_GITHUB_EVENT:-}}}}"
  local infer_expr
  infer_expr="'pull_request_review_thread' if isinstance(d.get('thread'),dict) else ('pull_request_review' if isinstance(d.get('review'),dict) and isinstance(d.get('pull_request'),dict) else ('pull_request_review_comment' if isinstance(d.get('comment'),dict) and isinstance(d.get('pull_request'),dict) else ('issue_comment' if isinstance(d.get('issue'),dict) and isinstance(d.get('comment'),dict) else ('pull_request' if isinstance(d.get('pull_request'),dict) else ('issues' if isinstance(d.get('issue'),dict) else ('push' if d.get('ref') else ''))))))"
  if [[ -z "$event_name" ]]; then
    event_name="$(payload_value "$payload_file" "$infer_expr")"
  elif [[ ! "$event_name" =~ ^(push|pull_request|issue_comment|issues|pull_request_review|pull_request_review_comment|pull_request_review_thread)$ ]]; then
    # Webhook relays sometimes forward the payload action (created/opened/...)
    # instead of the X-GitHub-Event header. Re-derive issue/PR/review events
    # from the payload; branch/tag creation payloads stay skipped.
    local ref_type
    ref_type="$(payload_value "$payload_file" "str(d.get('ref_type') or '')")"
    if [[ -z "$ref_type" ]]; then
      event_name="$(payload_value "$payload_file" "$infer_expr")"
    fi
  fi
  export GITHUB_EVENT_NAME="$event_name"
  log "dispatch event=$event_name"

  case "$event_name" in
    push)
      exec bash "${ROOT}/bot0/scripts/jenkins-run-github-merge-sync.sh"
      ;;
    pull_request)
      local action merged
      action="$(payload_value "$payload_file" "str(d.get('action') or '')")"
      merged="$(payload_value "$payload_file" "'true' if (d.get('pull_request') or {}).get('merged') else 'false'")"
      if [[ "$action" == "closed" && "$merged" == "true" ]]; then
        # Bot0 must push the merged base branch to GitCode before Bot1 closes the
        # mirror MR: GitCode marks the MR "merged" itself once a push to the target
        # branch contains all of its commits. Bot1 then verifies that state and only
        # closes MRs that did not become merged. A Bot0 failure must not skip cleanup.
        local bot0_rc=0
        log "sync merged base branch before mirror cleanup"
        bash "${ROOT}/bot0/scripts/jenkins-run-github-merge-sync.sh" || bot0_rc=$?
        if [[ "$bot0_rc" -ne 0 ]]; then
          log "WARNING: Bot0 base sync failed rc=$bot0_rc; mirror MR will be closed instead of merged"
        fi
        bash "${ROOT}/bot1/scripts/jenkins-run-pr-mirror.sh"
        exit "$bot0_rc"
      fi
      bash "${ROOT}/bot1/scripts/jenkins-run-pr-mirror.sh"
      ;;
    issue_comment)
      local is_pr
      is_pr="$(payload_value "$payload_file" "'true' if isinstance((d.get('issue') or {}).get('pull_request'),dict) else 'false'")"
      if [[ "$is_pr" == "true" ]]; then
        local comment_body
        comment_body="$(payload_value "$payload_file" "str((d.get('comment') or {}).get('body') or '')")"
        if [[ "$comment_body" == /retest || "$comment_body" =~ ^/retest[[:space:]] ]]; then
          log "re-run PR mirror before syncing /retest comment"
          bash "${ROOT}/bot1/scripts/jenkins-run-pr-mirror.sh"
        fi
        exec bash "${ROOT}/bot2/scripts/jenkins-run-ci-writeback.sh"
      fi
      exec bash "${ROOT}/bot3/scripts/jenkins-run-issue-sync.sh"
      ;;
    pull_request_review_comment|pull_request_review|pull_request_review_thread)
      exec bash "${ROOT}/bot2/scripts/jenkins-run-ci-writeback.sh"
      ;;
    issues)
      exec bash "${ROOT}/bot3/scripts/jenkins-run-issue-sync.sh"
      ;;
    *)
      log "skip unsupported GitHub event=$event_name"
      printf '{"ok": true, "action": "skipped", "reason": "unsupported_github_event"}\n'
      ;;
  esac
}

main "$@"
