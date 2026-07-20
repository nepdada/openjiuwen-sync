#!/usr/bin/env bash
# Build Bot 1 **studio** image (separate tag from main).
set -euo pipefail

export IMAGE_NAME="${IMAGE_NAME:-bot1-pr-mirror-studio}"
export DEPLOYMENT_NAME="${DEPLOYMENT_NAME:-bot1-pr-mirror-studio}"
export CONTAINER_NAME="${CONTAINER_NAME:-bot1}"
export LISTEN_PORT="${LISTEN_PORT:-8087}"

exec "$(dirname "$0")/build-image.sh"
