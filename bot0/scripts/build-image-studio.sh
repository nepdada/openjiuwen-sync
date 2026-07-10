#!/usr/bin/env bash
# Build Bot 0 **studio** image (separate tag from main).
set -euo pipefail

export IMAGE_NAME="${IMAGE_NAME:-bot0-gitcode-sync-studio}"
export DEPLOYMENT_NAME="${DEPLOYMENT_NAME:-bot0-gitcode-sync-studio}"
export CONTAINER_NAME="${CONTAINER_NAME:-bot0}"
export LISTEN_PORT="${LISTEN_PORT:-8083}"

exec "$(dirname "$0")/build-image.sh"
