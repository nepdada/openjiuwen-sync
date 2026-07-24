#!/usr/bin/env bash
# Build Bot 4 **studio** image (separate tag from main).
set -euo pipefail

export IMAGE_NAME="${IMAGE_NAME:-bot4-pr-sync-studio}"
export DEPLOYMENT_NAME="${DEPLOYMENT_NAME:-bot4-pr-sync-studio}"
export CONTAINER_NAME="${CONTAINER_NAME:-bot4}"
export LISTEN_PORT="${LISTEN_PORT:-8087}"

exec "$(dirname "$0")/build-image.sh"
