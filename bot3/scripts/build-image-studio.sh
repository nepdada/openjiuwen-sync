#!/usr/bin/env bash
# Build Bot 3 **studio** image (separate tag from main).
set -euo pipefail

export IMAGE_NAME="${IMAGE_NAME:-bot3-issue-sync-studio}"
export DEPLOYMENT_NAME="${DEPLOYMENT_NAME:-bot3-issue-sync-studio}"
export CONTAINER_NAME="${CONTAINER_NAME:-bot3}"
export LISTEN_PORT="${LISTEN_PORT:-8086}"

exec "$(dirname "$0")/build-image.sh"
