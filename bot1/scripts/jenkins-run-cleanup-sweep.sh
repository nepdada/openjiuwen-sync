#!/usr/bin/env bash
set -Eeuo pipefail

# Close Bot1 mirror MRs left open after their GitHub PR was merged/closed.
#
# Mirrors bot1/scripts/jenkins-run-pr-mirror.sh environment bootstrap so the
# sweep reads the same state and mirror map as the sync jobs:
#   OPENJIUWEN_SYNC_DATA_ROOT, ENV_FILE / BOT_MIRROR_MAP, tokens.
#
# Usage:
#   bash bot1/scripts/jenkins-run-cleanup-sweep.sh --dry-run
#   bash bot1/scripts/jenkins-run-cleanup-sweep.sh
#   bash bot1/scripts/jenkins-run-cleanup-sweep.sh --github-repo gh_org/repo
#   bash bot1/scripts/jenkins-run-cleanup-sweep.sh --scan-mirrors --dry-run

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PYTHON_BIN="${PYTHON_BIN:-python}"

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

main() {
  export PYTHONPATH="${ROOT}/bot1:${ROOT}:${ROOT}/GitCode-API${PYTHONPATH:+:${PYTHONPATH}}"
  if [[ -z "${ENV_FILE:-}" && -f "${ROOT}/bot1/bot1.env" ]]; then
    export ENV_FILE="${ROOT}/bot1/bot1.env"
  fi
  ensure_config_file
  : "${OPENJIUWEN_SYNC_DATA_ROOT:=${WORKSPACE:-$ROOT}/.openjiuwen-sync-data}"
  : "${BOT1_DATA_DIR:=${OPENJIUWEN_SYNC_DATA_ROOT}/bot1}"
  export OPENJIUWEN_SYNC_DATA_ROOT BOT1_DATA_DIR
  mkdir -p "$BOT1_DATA_DIR"

  log "cleanup sweep state_dir=${BOT1_DATA_DIR} env_file=${ENV_FILE:-<none>} args=$*"
  exec "$PYTHON_BIN" -m bot1_pr_mirror cleanup-sweep "$@"
}

main "$@"
