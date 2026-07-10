#!/usr/bin/env bash
# Build Bot 0 image from monorepo root. Always uses a unique tag.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BUILD_ID="${BUILD_ID:-$(date +%Y%m%d-%H%M%S)}"
IMAGE_NAME="${IMAGE_NAME:-bot0-gitcode-sync}"
DEPLOYMENT_NAME="${DEPLOYMENT_NAME:-bot0-gitcode-sync}"
CONTAINER_NAME="${CONTAINER_NAME:-bot0}"
LISTEN_PORT="${LISTEN_PORT:-8082}"
TAG="${IMAGE_NAME}:${BUILD_ID}"

echo "==> build context: ${ROOT}"
echo "==> image name:   ${IMAGE_NAME}"
echo "==> image tag:    ${TAG}"
echo "==> build id:     ${BUILD_ID}"
echo "==> deployment:   ${DEPLOYMENT_NAME}"

grep -q "class MergeEventHandler" "${ROOT}/bot0/bot0_gitcode_sync/handler.py" \
  || { echo "ERROR: handler.py missing MergeEventHandler — source not updated"; exit 1; }
grep -q "cmd_serve" "${ROOT}/bot0/bot0_gitcode_sync/__main__.py" \
  || { echo "ERROR: __main__.py missing serve command — source not updated"; exit 1; }
grep -q '"serve"' "${ROOT}/bot0/Dockerfile" \
  || { echo "ERROR: Dockerfile CMD is not serve mode — source not updated"; exit 1; }

docker build --no-cache \
  -f "${ROOT}/bot0/Dockerfile" \
  --build-arg "BOT0_BUILD_ID=${BUILD_ID}" \
  -t "${TAG}" \
  "${ROOT}"

echo ""
echo "export BOT0_IMAGE=${TAG}"
echo ""
echo "Import into k3s:"
echo "  docker save ${TAG} | sudo k3s ctr images import -"
echo ""
echo "Rollout:"
echo "  kubectl -n prow set image deployment/${DEPLOYMENT_NAME} ${CONTAINER_NAME}=${TAG}"
echo "  kubectl -n prow rollout status deployment/${DEPLOYMENT_NAME}"
echo ""
echo "Verify build id (no curl in image — use python):"
echo "  kubectl -n prow exec deploy/${DEPLOYMENT_NAME} -- python -c \"import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:${LISTEN_PORT}/health').read().decode())\""
