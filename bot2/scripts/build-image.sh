#!/usr/bin/env bash
# Build Bot 2 image from monorepo root. Always uses a unique tag.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BUILD_ID="${BUILD_ID:-$(date +%Y%m%d-%H%M%S)}"
IMAGE_NAME="${IMAGE_NAME:-bot2-ci-writeback}"
DEPLOYMENT_NAME="${DEPLOYMENT_NAME:-bot2-ci-writeback}"
CONTAINER_NAME="${CONTAINER_NAME:-bot2}"
LISTEN_PORT="${LISTEN_PORT:-8081}"
TAG="${IMAGE_NAME}:${BUILD_ID}"

echo "==> build context: ${ROOT}"
echo "==> image name:   ${IMAGE_NAME}"
echo "==> image tag:    ${TAG}"
echo "==> build id:     ${BUILD_ID}"
echo "==> deployment:   ${DEPLOYMENT_NAME}"

grep -q "class HealthServer" "${ROOT}/bot2/bot2_ci_writeback/health.py" \
  || { echo "ERROR: health.py missing — source not updated"; exit 1; }

docker build --no-cache \
  -f "${ROOT}/bot2/Dockerfile" \
  --build-arg "BOT2_BUILD_ID=${BUILD_ID}" \
  -t "${TAG}" \
  "${ROOT}"

echo ""
echo "export BOT2_IMAGE=${TAG}"
echo ""
echo "Import into k3s:"
echo "  docker save ${TAG} | sudo k3s ctr images import -"
echo ""
echo "Rollout:"
echo "  kubectl -n prow set image deployment/${DEPLOYMENT_NAME} ${CONTAINER_NAME}=${TAG}"
echo "  kubectl -n prow rollout status deployment/${DEPLOYMENT_NAME}"
echo ""
echo "Verify build id:"
echo "  kubectl -n prow exec deploy/${DEPLOYMENT_NAME} -- python -c \"import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:${LISTEN_PORT}/health').read().decode())\""
