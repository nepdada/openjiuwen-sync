#!/usr/bin/env bash
set -Eeuo pipefail

# Jenkins-friendly Bot1 MVP:
# GitHub PR -> GitCode mirror branch + GitCode PR.
#
# Required:
#   GITHUB_TOKEN
#   GITCODE_ACCESS_TOKEN
#   GITHUB_REPO=owner/repo              or BOT_MIRROR_MAP=github:gitcode
#   GITCODE_REPO=owner/repo             or BOT_MIRROR_MAP=github:gitcode
#   GITHUB_PR=123                       or CHANGE_ID / webhook payload
#
# Optional:
#   SOURCE_DIR=$WORKSPACE               local Jenkins checkout, default WORKSPACE/PWD
#   WEBHOOK_PAYLOAD_FILE=/path/payload  raw GitHub webhook JSON
#   WEBHOOK_PAYLOAD='{"...": "..."}'    raw GitHub webhook JSON
#   GITHUB_EVENT_NAME=issue_comment     used with /retest
#   BOT1_ENFORCE_GATE=true              check mergeable + CLA + statuses
#   BOT1_TRIGGER_CODEARTS_CI=true       call GitCode request_test endpoint
#   BOT1_STATE_FILE=/path/bot1-state.json

SCRIPT_NAME="$(basename "$0")"
TMP_DIR=""

log() {
  printf '[%s] %s\n' "$SCRIPT_NAME" "$*" >&2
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

need_cmd() {
  command -v "$1" >/dev/null 2>&1 || die "missing command: $1"
}

env_bool() {
  case "${1:-}" in
    1|true|TRUE|yes|YES|on|ON) return 0 ;;
    *) return 1 ;;
  esac
}

urlencode() {
  python3 - "$1" <<'PY'
import sys
from urllib.parse import quote
print(quote(sys.argv[1], safe=""))
PY
}

write_payload_file_if_present() {
  local file="$1"
  if [[ -n "${WEBHOOK_PAYLOAD_FILE:-}" && -f "${WEBHOOK_PAYLOAD_FILE:-}" ]]; then
    printf '%s\n' "$WEBHOOK_PAYLOAD_FILE"
    return
  fi
  if [[ -n "${GITHUB_EVENT_PATH:-}" && -f "${GITHUB_EVENT_PATH:-}" ]]; then
    printf '%s\n' "$GITHUB_EVENT_PATH"
    return
  fi
  if [[ -n "${WEBHOOK_PAYLOAD:-}" ]]; then
    printf '%s' "$WEBHOOK_PAYLOAD" >"$file"
    printf '%s\n' "$file"
    return
  fi
  if [[ -n "${payload:-}" ]]; then
    printf '%s' "$payload" >"$file"
    printf '%s\n' "$file"
    return
  fi
}

load_payload_env() {
  local file="$1"
  [[ -n "$file" && -f "$file" ]] || return 0
  local env_file="$TMP_DIR/payload.env"
  python3 - "$file" >"$env_file" <<'PY'
import json
import shlex
import sys

with open(sys.argv[1], "r", encoding="utf-8") as fh:
    payload = json.load(fh)

def emit(key, value):
    if value is None:
        value = ""
    print(f"{key}={shlex.quote(str(value))}")

action = payload.get("action", "")
emit("PAYLOAD_ACTION", action)

if isinstance(payload.get("pull_request"), dict):
    pr = payload["pull_request"]
    repo = (pr.get("base") or {}).get("repo") or payload.get("repository") or {}
    emit("PAYLOAD_EVENT_KIND", "pull_request")
    emit("PAYLOAD_IS_PR", "1")
    emit("PAYLOAD_GITHUB_REPO", repo.get("full_name", ""))
    emit("PAYLOAD_GITHUB_PR", pr.get("number", ""))
elif isinstance(payload.get("issue"), dict) and isinstance(payload.get("comment"), dict):
    issue = payload["issue"]
    repo = payload.get("repository") or {}
    is_pr = isinstance(issue.get("pull_request"), dict)
    emit("PAYLOAD_EVENT_KIND", "issue_comment")
    emit("PAYLOAD_IS_PR", "1" if is_pr else "")
    emit("PAYLOAD_GITHUB_REPO", repo.get("full_name", ""))
    emit("PAYLOAD_GITHUB_PR", issue.get("number", ""))
    emit("PAYLOAD_COMMENT_BODY", (payload.get("comment") or {}).get("body", ""))
else:
    emit("PAYLOAD_EVENT_KIND", "")
    emit("PAYLOAD_IS_PR", "")
PY
  # shellcheck disable=SC1090
  source "$env_file"
}

parse_mirror_map_defaults() {
  local raw="${BOT_MIRROR_MAP:-}"
  [[ -n "$raw" ]] || return 0
  local first="${raw%% *}"
  [[ "$first" == *:* ]] || return 0

  local left="${first%%:*}"
  local right="${first#*:}"
  local github="${left%%@*}"
  local gitcode="${right%%@*}"
  local branch_repo=""
  if [[ "$right" == *@* ]]; then
    branch_repo="${right##*@}"
  fi

  : "${GITHUB_REPO:=$github}"
  : "${GITCODE_REPO:=$gitcode}"
  if [[ -n "$branch_repo" ]]; then
    : "${GITCODE_BRANCH_REPO:=$branch_repo}"
  fi
}

api_request() {
  local method="$1"
  local url="$2"
  local out="$3"
  local auth_header="$4"
  local data_file="${5:-}"
  local status
  local args=(-sS -X "$method" -o "$out" -w "%{http_code}" --retry 2 --connect-timeout "${CURL_CONNECT_TIMEOUT:-20}" --max-time "${CURL_MAX_TIME:-120}" -H "$auth_header" -H "Accept: application/json")
  if [[ -n "$data_file" ]]; then
    args+=(-H "Content-Type: application/json" --data-binary "@$data_file")
  fi
  status="$(curl "${args[@]}" "$url")" || {
    [[ -s "$out" ]] && sed -n '1,120p' "$out" >&2 || true
    die "curl failed: $method $url"
  }
  if [[ ! "$status" =~ ^2 ]]; then
    log "$method $url returned HTTP $status"
    [[ -s "$out" ]] && sed -n '1,120p' "$out" >&2 || true
    return 1
  fi
}

github_get() {
  api_request GET "$1" "$2" "Authorization: Bearer $GITHUB_TOKEN"
}

github_post() {
  api_request POST "$1" "$3" "Authorization: Bearer $GITHUB_TOKEN" "$2"
}

github_patch() {
  api_request PATCH "$1" "$3" "Authorization: Bearer $GITHUB_TOKEN" "$2"
}

github_delete() {
  local out="$2"
  local status
  status="$(curl -sS -X DELETE -o "$out" -w "%{http_code}" --retry 2 --connect-timeout "${CURL_CONNECT_TIMEOUT:-20}" --max-time "${CURL_MAX_TIME:-120}" -H "Authorization: Bearer $GITHUB_TOKEN" -H "Accept: application/vnd.github+json" "$1")" || return 0
  [[ "$status" == 404 || "$status" =~ ^2 ]]
}

gitcode_get() {
  api_request GET "$1" "$2" "Authorization: Bearer $GITCODE_ACCESS_TOKEN"
}

gitcode_post() {
  api_request POST "$1" "$3" "Authorization: Bearer $GITCODE_ACCESS_TOKEN" "$2"
}

gitcode_patch() {
  api_request PATCH "$1" "$3" "Authorization: Bearer $GITCODE_ACCESS_TOKEN" "$2"
}

split_repo() {
  local full="$1"
  [[ "$full" == */* ]] || die "invalid repo '$full', expected owner/repo"
  printf '%s\n' "${full%%/*}" "${full#*/}"
}

extract_pr_env() {
  local json_file="$1"
  local env_file="$2"
  python3 - "$json_file" >"$env_file" <<'PY'
import json
import shlex
import sys

with open(sys.argv[1], "r", encoding="utf-8") as fh:
    pr = json.load(fh)

def emit(key, value):
    if value is None:
        value = ""
    print(f"{key}={shlex.quote(str(value))}")

def repo_full(obj):
    return (obj or {}).get("full_name", "")

head = pr.get("head") or {}
base = pr.get("base") or {}
user = pr.get("user") or {}
emit("PR_NUMBER", pr.get("number", ""))
emit("PR_STATE", pr.get("state", ""))
emit("PR_MERGED", pr.get("merged", False))
emit("PR_TITLE", pr.get("title", ""))
emit("PR_BODY", pr.get("body", ""))
emit("PR_URL", pr.get("html_url", ""))
emit("PR_USER", user.get("login", ""))
emit("PR_HEAD_SHA", head.get("sha", ""))
emit("PR_HEAD_REF", head.get("ref", ""))
emit("PR_HEAD_REPO", repo_full(head.get("repo")))
emit("PR_BASE_REF", base.get("ref", ""))
emit("PR_BASE_SHA", base.get("sha", ""))
emit("PR_BASE_REPO", repo_full(base.get("repo")))
emit("PR_MERGEABLE", pr.get("mergeable", ""))
emit("PR_MERGEABLE_STATE", pr.get("mergeable_state", ""))
PY
}

write_json_payload() {
  local path="$1"
  shift
  python3 - "$path" "$@" <<'PY'
import json
import os
import sys

path = sys.argv[1]
mode = sys.argv[2]

github_repo = os.environ["GITHUB_REPO"]
github_pr = int(os.environ["GITHUB_PR"])
gitcode_repo = os.environ["GITCODE_REPO"]
gitcode_owner, gitcode_name = gitcode_repo.split("/", 1)
gitcode_mr = int(os.environ.get("GITCODE_PR_NUMBER") or "0")
title = os.environ.get("PR_TITLE", "")
if len(title) > 80:
    title = title[:77] + "..."
mirror_title = f"[mirror] {github_repo}#{github_pr}" + (f": {title}" if title else "")

meta = "\n".join([
    "<!-- bot1-mirror-meta -->",
    f"github_pr: {github_pr}",
    f"head_repo: {os.environ.get('PR_HEAD_REPO', github_repo)}",
    f"head_ref: {os.environ.get('PR_HEAD_REF', '')}",
    f"head_sha: {os.environ.get('PR_HEAD_SHA', '')}",
    f"base_repo: {github_repo}",
    f"base_ref: {os.environ.get('PR_BASE_REF', os.environ.get('BASE_BRANCH', 'main'))}",
    f"github_repo: {github_repo}",
    f"base_branch: {os.environ.get('PR_BASE_REF', os.environ.get('BASE_BRANCH', 'main'))}",
    f"base_sha: {os.environ.get('PR_BASE_SHA', '')}",
    f"github_user: {os.environ.get('PR_USER', '')}",
    "<!-- /bot1-mirror-meta -->",
])
source_body = os.environ.get("PR_BODY", "").strip()
body_parts = [meta, "GitHub PR mirror for CodeArts CI."]
if source_body:
    body_parts.append("<!-- bot1-source-body -->\n" + source_body + "\n<!-- /bot1-source-body -->")
body = "\n\n".join(body_parts)
if gitcode_mr > 0:
    gh_url = os.environ.get("PR_URL") or f"https://github.com/{github_repo}/pull/{github_pr}"
    gc_url = f"https://gitcode.com/{gitcode_owner}/{gitcode_name}/merge_requests/{gitcode_mr}"
    body = f"Paired: [GitHub #{github_pr}]({gh_url}) -> [GitCode !{gitcode_mr}]({gc_url})\n\n{body}"

payload = {
    "title": mirror_title,
    "body": body,
    "description": body,
}
if mode == "create":
    payload.update({
        "head": os.environ["GITCODE_PR_HEAD"],
        "base": os.environ.get("PR_BASE_REF") or os.environ.get("BASE_BRANCH", "main"),
        "labels": os.environ.get("GITCODE_MIRROR_LABEL", "github-mirror"),
    })
    fork_path = os.environ.get("GITCODE_FORK_PATH", "")
    if fork_path:
        payload["fork_path"] = fork_path
elif mode == "update":
    payload["base"] = os.environ.get("PR_BASE_REF") or os.environ.get("BASE_BRANCH", "main")

with open(path, "w", encoding="utf-8") as fh:
    json.dump(payload, fh, ensure_ascii=False)
PY
}

extract_gitcode_pr_number() {
  python3 - "$1" <<'PY'
import json
import sys

with open(sys.argv[1], "r", encoding="utf-8") as fh:
    data = json.load(fh)
if isinstance(data, dict):
    print(data.get("number") or data.get("iid") or "")
else:
    print("")
PY
}

find_open_gitcode_pr() {
  local list_file="$1"
  python3 - "$list_file" "$GITHUB_PR" "$MIRROR_BRANCH" <<'PY'
import json
import re
import sys

with open(sys.argv[1], "r", encoding="utf-8") as fh:
    data = json.load(fh)
github_pr = int(sys.argv[2])
branch = sys.argv[3]
items = data if isinstance(data, list) else data.get("items") or data.get("pulls") or []
meta_re = re.compile(r"^github_pr:\s*(\d+)\s*$", re.MULTILINE)
for item in items:
    if not isinstance(item, dict):
        continue
    body = str(item.get("body") or item.get("description") or "")
    source_branch = str(item.get("source_branch") or item.get("head") or "")
    short_branch = source_branch.split(":", 1)[-1]
    number = item.get("number") or item.get("iid")
    if not number:
        continue
    match = meta_re.search(body)
    if match and int(match.group(1)) == github_pr:
        print(number)
        sys.exit(0)
    if short_branch == branch:
        print(number)
        sys.exit(0)
print("")
PY
}

write_state() {
  [[ -n "${BOT1_STATE_FILE:-}" ]] || return 0
  python3 - "$BOT1_STATE_FILE" <<'PY'
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
import sys

path = Path(sys.argv[1])
path.parent.mkdir(parents=True, exist_ok=True)
if path.exists():
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        data = {}
else:
    data = {}
data.setdefault("version", 1)
data.setdefault("deliveries", {})
data.setdefault("pending_prs", {})
syncs = data.setdefault("syncs", {})

now = datetime.now(timezone.utc).isoformat()
github_repo = os.environ["GITHUB_REPO"]
github_pr = int(os.environ["GITHUB_PR"])
state_key = f"{github_repo}#{github_pr}"
gitcode_owner, gitcode_repo = os.environ["GITCODE_REPO"].split("/", 1)
record = {
    "state_key": state_key,
    "github_pr": github_pr,
    "github_repo": github_repo,
    "mirror_branch": os.environ["MIRROR_BRANCH"],
    "base_branch": os.environ.get("PR_BASE_REF") or os.environ.get("BASE_BRANCH", "main"),
    "last_base_sha": os.environ.get("PR_BASE_SHA", ""),
    "gitcode_owner": gitcode_owner,
    "gitcode_repo": gitcode_repo,
    "gitcode_pr_number": int(os.environ.get("GITCODE_PR_NUMBER") or "0") or None,
    "last_head_sha": os.environ.get("PR_HEAD_SHA", ""),
    "last_sync_at": now,
    "ci_triggered_at": now,
    "status": os.environ.get("BOT1_STATE_STATUS", "active"),
    "snapshots": [{
        "mirror_branch": os.environ["MIRROR_BRANCH"],
        "head_sha": os.environ.get("PR_HEAD_SHA", ""),
        "base_sha": os.environ.get("PR_BASE_SHA", ""),
        "gitcode_pr_number": int(os.environ.get("GITCODE_PR_NUMBER") or "0") or None,
        "synced_at": now,
    }],
    "bot2": {"ci_result_sha": None, "writeback_status": "pending", "extra": {}},
    "pending_github_issue_links": [],
    "pending_gitcode_issue_links": [],
    "linked_gitcode_issues": [],
    "linked_github_issues": [],
    "linked_issue_pairs": [],
    "known_pairs": [],
    "tombstones": [],
    "github_managed_block_hash": None,
    "gitcode_managed_block_hash": None,
    "last_github_native_issues": [],
    "pending_issue_links": [],
    "pair_line_ok": False,
}
syncs[state_key] = record
fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
with os.fdopen(fd, "w", encoding="utf-8") as fh:
    json.dump(data, fh, indent=2, ensure_ascii=False)
    fh.write("\n")
os.replace(tmp, path)
PY
}

main() {
  need_cmd bash
  need_cmd git
  need_cmd curl
  need_cmd python3

  TMP_DIR="$(mktemp -d)"

  local payload_path=""
  payload_path="$(write_payload_file_if_present "$TMP_DIR/webhook.json" || true)"
  load_payload_env "$payload_path"

  : "${GITHUB_EVENT_NAME:=${PAYLOAD_EVENT_KIND:-${X_GITHUB_EVENT:-}}}"
  : "${ACTION:=${PAYLOAD_ACTION:-${action:-}}}"
  : "${COMMENT_BODY:=${PAYLOAD_COMMENT_BODY:-${comment_body:-}}}"
  : "${GITHUB_PR:=${PAYLOAD_GITHUB_PR:-${CHANGE_ID:-${ghprbPullId:-}}}}"
  : "${GITHUB_REPO:=${PAYLOAD_GITHUB_REPO:-${github_repo:-}}}"

  parse_mirror_map_defaults

  : "${SOURCE_DIR:=${WORKSPACE:-$PWD}}"
  : "${GITHUB_API:=https://api.github.com}"
  : "${GITCODE_API:=https://api.gitcode.com/api/v5}"
  : "${GITCODE_PUSH_HOST:=gitcode.com}"
  : "${BOT1_FETCH_PR_HEAD:=auto}"
  : "${BOT1_MARK_CI_RUNNING:=false}"
  : "${BOT1_WRITE_GITHUB_PAIR_LINE:=false}"

  [[ -n "${GITHUB_TOKEN:-}" ]] || die "GITHUB_TOKEN is required"
  [[ -n "${GITCODE_ACCESS_TOKEN:-}" ]] || die "GITCODE_ACCESS_TOKEN is required"
  [[ -n "${GITHUB_REPO:-}" ]] || die "GITHUB_REPO is required"
  [[ -n "${GITHUB_PR:-}" ]] || die "GITHUB_PR or CHANGE_ID is required"
  [[ -n "${GITCODE_REPO:-}" ]] || die "GITCODE_REPO or BOT_MIRROR_MAP is required"
  [[ -d "$SOURCE_DIR/.git" ]] || die "SOURCE_DIR is not a git checkout: $SOURCE_DIR"
  : "${GITCODE_BRANCH_REPO:=$GITCODE_REPO}"

  if [[ "${GITHUB_EVENT_NAME:-}" == "issue_comment" ]]; then
    [[ "${PAYLOAD_IS_PR:-${is_pr:-}}" == "1" || -n "${is_pr:-}" ]] || {
      log "skip: issue_comment is not on a PR"
      exit 0
    }
    [[ "${ACTION:-}" == "created" || -z "${ACTION:-}" ]] || {
      log "skip: issue_comment action=$ACTION"
      exit 0
    }
    [[ "$COMMENT_BODY" =~ ^/retest([[:space:]]|$) ]] || {
      log "skip: comment is not /retest"
      exit 0
    }
    log "accepted /retest for $GITHUB_REPO#$GITHUB_PR"
  elif [[ "${GITHUB_EVENT_NAME:-}" == "pull_request" && -n "${ACTION:-}" ]]; then
    case "$ACTION" in
      opened|synchronize|reopened|edited|closed) ;;
      *) log "skip: unsupported pull_request action=$ACTION"; exit 0 ;;
    esac
  fi

  local pr_json="$TMP_DIR/github-pr.json"
  github_get "$GITHUB_API/repos/$GITHUB_REPO/pulls/$GITHUB_PR" "$pr_json"
  extract_pr_env "$pr_json" "$TMP_DIR/pr.env"
  # shellcheck disable=SC1090
  source "$TMP_DIR/pr.env"

  : "${BASE_BRANCH:=${PR_BASE_REF:-main}}"
  MIRROR_BRANCH="${MIRROR_BRANCH:-github-pr-${GITHUB_PR}}"
  export GITHUB_REPO GITHUB_PR GITCODE_REPO GITCODE_BRANCH_REPO BASE_BRANCH MIRROR_BRANCH
  export PR_NUMBER PR_STATE PR_MERGED PR_TITLE PR_BODY PR_URL PR_USER PR_HEAD_SHA PR_HEAD_REF PR_HEAD_REPO PR_BASE_REF PR_BASE_SHA PR_BASE_REPO

  IFS=/ read -r GITCODE_OWNER GITCODE_NAME <<<"$GITCODE_REPO"
  IFS=/ read -r BRANCH_OWNER BRANCH_NAME <<<"$GITCODE_BRANCH_REPO"
  [[ -n "$GITCODE_OWNER" && -n "$GITCODE_NAME" ]] || die "invalid GITCODE_REPO: $GITCODE_REPO"
  [[ -n "$BRANCH_OWNER" && -n "$BRANCH_NAME" ]] || die "invalid GITCODE_BRANCH_REPO: $GITCODE_BRANCH_REPO"

  if [[ "$GITCODE_BRANCH_REPO" != "$GITCODE_REPO" ]]; then
    GITCODE_PR_HEAD="$BRANCH_OWNER:$MIRROR_BRANCH"
    GITCODE_FORK_PATH="$GITCODE_BRANCH_REPO"
  else
    GITCODE_PR_HEAD="$MIRROR_BRANCH"
    GITCODE_FORK_PATH=""
  fi
  export GITCODE_PR_HEAD GITCODE_FORK_PATH

  if [[ "$PR_STATE" != "open" || "${ACTION:-}" == "closed" ]]; then
    log "cleanup mode for $GITHUB_REPO#$GITHUB_PR state=$PR_STATE action=${ACTION:-}"
    local list_json="$TMP_DIR/gitcode-pulls.json"
    gitcode_get "$GITCODE_API/repos/$GITCODE_OWNER/$GITCODE_NAME/pulls?state=open&per_page=100" "$list_json" || true
    GITCODE_PR_NUMBER="$(find_open_gitcode_pr "$list_json" || true)"
    export GITCODE_PR_NUMBER
    if [[ -n "$GITCODE_PR_NUMBER" ]]; then
      printf '{"state":"closed"}' >"$TMP_DIR/close.json"
      gitcode_patch "$GITCODE_API/repos/$GITCODE_OWNER/$GITCODE_NAME/pulls/$GITCODE_PR_NUMBER" "$TMP_DIR/close.json" "$TMP_DIR/close.out" || true
      log "closed GitCode mirror PR !$GITCODE_PR_NUMBER"
    fi
    local branch_token="${GITCODE_BRANCH_TOKEN:-$GITCODE_ACCESS_TOKEN}"
    local encoded_token
    encoded_token="$(urlencode "$branch_token")"
    local push_url="${GITCODE_PUSH_URL:-https://oauth2:${encoded_token}@${GITCODE_PUSH_HOST}/${BRANCH_OWNER}/${BRANCH_NAME}.git}"
    git -C "$SOURCE_DIR" -c http.version=HTTP/1.1 push "$push_url" ":refs/heads/$MIRROR_BRANCH" >/dev/null 2>&1 || true
    BOT1_STATE_STATUS=cleaned
    export BOT1_STATE_STATUS
    write_state
    exit 0
  fi

  if env_bool "${BOT1_ENFORCE_GATE:-false}"; then
    if [[ "$PR_MERGEABLE" != "True" && "$PR_MERGEABLE" != "true" ]]; then
      log "skip: PR is not mergeable yet (mergeable=$PR_MERGEABLE)"
      exit 0
    fi
    if [[ "$PR_MERGEABLE_STATE" == "dirty" ]]; then
      log "skip: PR has merge conflicts"
      exit 0
    fi
    local status_json="$TMP_DIR/github-status.json"
    github_get "$GITHUB_API/repos/$GITHUB_REPO/commits/$PR_HEAD_SHA/status" "$status_json"
    local gate_reason="ready"
    set +e
    gate_reason="$(python3 - "$status_json" <<'PY'
import json
import sys
data = json.load(open(sys.argv[1], encoding="utf-8"))
statuses = data.get("statuses") or []
cla = [s for s in statuses if s.get("context") in {"license/cla", "CLA Assistant"}]
if cla and not any(s.get("state") == "success" for s in cla):
    print("cla_not_signed")
    sys.exit(2)
if statuses and data.get("state") != "success":
    print("checks_not_green")
    sys.exit(3)
print("ready")
PY
)"; gate_rc=$?
    set -e
    case "$gate_rc" in
      0) ;;
      2) log "skip: cla_not_signed"; exit 0 ;;
      3) log "skip: checks_not_green"; exit 0 ;;
      *) die "failed to evaluate GitHub status gate: $gate_reason" ;;
    esac
  fi

  local push_src="$PR_HEAD_SHA"
  if ! git -C "$SOURCE_DIR" cat-file -e "$PR_HEAD_SHA^{commit}" 2>/dev/null; then
    if [[ "$BOT1_FETCH_PR_HEAD" == "false" ]]; then
      die "PR head $PR_HEAD_SHA is not in local checkout and BOT1_FETCH_PR_HEAD=false"
    fi
    log "fetch GitHub pull/$GITHUB_PR/head because PR head is not in local checkout"
    git -C "$SOURCE_DIR" -c http.version=HTTP/1.1 fetch origin "+refs/pull/$GITHUB_PR/head:refs/remotes/origin/pr/$GITHUB_PR"
    push_src="refs/remotes/origin/pr/$GITHUB_PR"
  fi

  if [[ -f "$SOURCE_DIR/.git/shallow" ]]; then
    log "checkout is shallow; trying to unshallow before GitCode push"
    git -C "$SOURCE_DIR" -c http.version=HTTP/1.1 fetch --unshallow origin || log "unshallow failed; continue with current objects"
  fi

  local branch_token="${GITCODE_BRANCH_TOKEN:-$GITCODE_ACCESS_TOKEN}"
  local encoded_token
  encoded_token="$(urlencode "$branch_token")"
  local push_url="${GITCODE_PUSH_URL:-https://oauth2:${encoded_token}@${GITCODE_PUSH_HOST}/${BRANCH_OWNER}/${BRANCH_NAME}.git}"
  log "push $push_src -> $GITCODE_BRANCH_REPO:$MIRROR_BRANCH"
  git -C "$SOURCE_DIR" -c http.version=HTTP/1.1 push --force "$push_url" "$push_src:refs/heads/$MIRROR_BRANCH"

  local list_json="$TMP_DIR/gitcode-pulls.json"
  gitcode_get "$GITCODE_API/repos/$GITCODE_OWNER/$GITCODE_NAME/pulls?state=open&per_page=100" "$list_json"
  GITCODE_PR_NUMBER="$(find_open_gitcode_pr "$list_json" || true)"
  export GITCODE_PR_NUMBER

  if [[ -n "$GITCODE_PR_NUMBER" ]]; then
    log "update existing GitCode mirror PR !$GITCODE_PR_NUMBER"
    write_json_payload "$TMP_DIR/update.json" update
    gitcode_patch "$GITCODE_API/repos/$GITCODE_OWNER/$GITCODE_NAME/pulls/$GITCODE_PR_NUMBER" "$TMP_DIR/update.json" "$TMP_DIR/update.out"
  else
    log "create GitCode mirror PR from $GITCODE_PR_HEAD to $BASE_BRANCH"
    write_json_payload "$TMP_DIR/create.json" create
    if gitcode_post "$GITCODE_API/repos/$GITCODE_OWNER/$GITCODE_NAME/pulls" "$TMP_DIR/create.json" "$TMP_DIR/create.out"; then
      GITCODE_PR_NUMBER="$(extract_gitcode_pr_number "$TMP_DIR/create.out")"
      export GITCODE_PR_NUMBER
    else
      log "create failed; re-scan open PRs in case it already exists"
      gitcode_get "$GITCODE_API/repos/$GITCODE_OWNER/$GITCODE_NAME/pulls?state=open&per_page=100" "$list_json"
      GITCODE_PR_NUMBER="$(find_open_gitcode_pr "$list_json" || true)"
      export GITCODE_PR_NUMBER
      [[ -n "$GITCODE_PR_NUMBER" ]] || die "GitCode PR create failed and no existing mirror PR was found"
    fi
    [[ -n "$GITCODE_PR_NUMBER" ]] || {
      gitcode_get "$GITCODE_API/repos/$GITCODE_OWNER/$GITCODE_NAME/pulls?state=open&per_page=100" "$list_json"
      GITCODE_PR_NUMBER="$(find_open_gitcode_pr "$list_json" || true)"
      export GITCODE_PR_NUMBER
    }
    [[ -n "$GITCODE_PR_NUMBER" ]] || die "cannot resolve created GitCode PR number"
    write_json_payload "$TMP_DIR/pair-update.json" update
    gitcode_patch "$GITCODE_API/repos/$GITCODE_OWNER/$GITCODE_NAME/pulls/$GITCODE_PR_NUMBER" "$TMP_DIR/pair-update.json" "$TMP_DIR/pair-update.out" || true
  fi

  if env_bool "${BOT1_TRIGGER_CODEARTS_CI:-false}"; then
    printf '{"env":"%s"}' "${CODEARTS_TEST_ENV:-ci}" >"$TMP_DIR/request-test.json"
    gitcode_post "$GITCODE_API/repos/$GITCODE_OWNER/$GITCODE_NAME/pulls/$GITCODE_PR_NUMBER/test" "$TMP_DIR/request-test.json" "$TMP_DIR/request-test.out" || log "CodeArts request_test failed; mirror PR still exists"
  fi

  if env_bool "$BOT1_MARK_CI_RUNNING"; then
    github_delete "$GITHUB_API/repos/$GITHUB_REPO/issues/$GITHUB_PR/labels/ci-successful" "$TMP_DIR/rm-ci-successful.out" || true
    github_delete "$GITHUB_API/repos/$GITHUB_REPO/issues/$GITHUB_PR/labels/ci-failed" "$TMP_DIR/rm-ci-failed.out" || true
    printf '{"labels":["ci-running"]}' >"$TMP_DIR/ci-running.json"
    github_post "$GITHUB_API/repos/$GITHUB_REPO/issues/$GITHUB_PR/labels" "$TMP_DIR/ci-running.json" "$TMP_DIR/ci-running.out" || log "failed to add GitHub ci-running label"
  fi

  if env_bool "$BOT1_WRITE_GITHUB_PAIR_LINE"; then
    python3 - "$TMP_DIR/github-body.json" <<'PY'
import json
import os
import sys
github_repo = os.environ["GITHUB_REPO"]
github_pr = int(os.environ["GITHUB_PR"])
gitcode_owner, gitcode_repo = os.environ["GITCODE_REPO"].split("/", 1)
gitcode_pr = int(os.environ["GITCODE_PR_NUMBER"])
line = (
    f"Paired: [GitHub #{github_pr}](https://github.com/{github_repo}/pull/{github_pr}) "
    f"-> [GitCode !{gitcode_pr}](https://gitcode.com/{gitcode_owner}/{gitcode_repo}/merge_requests/{gitcode_pr})"
)
body = os.environ.get("PR_BODY", "")
if line not in body:
    body = line + ("\n\n" + body if body else "")
json.dump({"body": body}, open(sys.argv[1], "w", encoding="utf-8"), ensure_ascii=False)
PY
    github_patch "$GITHUB_API/repos/$GITHUB_REPO/pulls/$GITHUB_PR" "$TMP_DIR/github-body.json" "$TMP_DIR/github-body.out" || log "failed to write GitHub pair line"
  fi

  BOT1_STATE_STATUS=active
  export BOT1_STATE_STATUS GITCODE_PR_NUMBER
  write_state
  log "done: $GITHUB_REPO#$GITHUB_PR -> $GITCODE_REPO!$GITCODE_PR_NUMBER branch=$MIRROR_BRANCH head=${PR_HEAD_SHA:0:7}"
}

main "$@"
