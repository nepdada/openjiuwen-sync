#!/usr/bin/env bash
# Build Bot 2 **studio** image (separate tag from main).
set -euo pipefail

export IMAGE_NAME="${IMAGE_NAME:-bot2-ci-writeback-studio}"
export DEPLOYMENT_NAME="${DEPLOYMENT_NAME:-bot2-ci-writeback-studio}"
export CONTAINER_NAME="${CONTAINER_NAME:-bot2}"
export LISTEN_PORT="${LISTEN_PORT:-8084}"

exec "$(dirname "$0")/build-image.sh"
