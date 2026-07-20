#!/usr/bin/env bash
# Build Bot 1 image from monorepo root. Always uses a unique tag.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BUILD_ID="${BUILD_ID:-$(date +%Y%m%d-%H%M%S)}"
IMAGE_NAME="${IMAGE_NAME:-bot1-pr-mirror}"
DEPLOYMENT_NAME="${DEPLOYMENT_NAME:-bot1-pr-mirror}"
CONTAINER_NAME="${CONTAINER_NAME:-bot1}"
LISTEN_PORT="${LISTEN_PORT:-8080}"
TAG="${IMAGE_NAME}:${BUILD_ID}"

echo "==> build context: ${ROOT}"
echo "==> image name:   ${IMAGE_NAME}"
echo "==> image tag:    ${TAG}"
echo "==> build id:     ${BUILD_ID}"
echo "==> deployment:   ${DEPLOYMENT_NAME}"

# Quick sanity check before docker build
grep -q "cmd_serve" "${ROOT}/bot1/bot1_pr_mirror/__main__.py" \
  || { echo "ERROR: __main__.py missing serve command — source not updated"; exit 1; }
grep -q "WebhookServer" "${ROOT}/bot1/bot1_pr_mirror/server.py" \
  || { echo "ERROR: server.py missing WebhookServer — source not updated"; exit 1; }
grep -q '"serve"' "${ROOT}/bot1/Dockerfile" \
  || { echo "ERROR: Dockerfile CMD is not serve mode — source not updated"; exit 1; }

docker build --no-cache \
  -f "${ROOT}/bot1/Dockerfile" \
  --build-arg "BOT1_BUILD_ID=${BUILD_ID}" \
  -t "${TAG}" \
  "${ROOT}"

echo ""
echo "export BOT1_IMAGE=${TAG}"
echo ""
echo "Import into k3s:"
echo "  docker save ${TAG} | sudo k3s ctr images import -"
echo ""
echo "Rollout:"
echo "  kubectl -n prow set image deployment/${DEPLOYMENT_NAME} ${CONTAINER_NAME}=${TAG}"
echo "  kubectl -n prow rollout status deployment/${DEPLOYMENT_NAME}"
echo ""
echo "Verify build id:"
echo "  kubectl -n prow exec deploy/${DEPLOYMENT_NAME} -- curl -sS http://127.0.0.1:${LISTEN_PORT}/health"
