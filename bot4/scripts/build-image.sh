#!/usr/bin/env bash
# Build Bot 4 image from monorepo root. Always uses a unique tag.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BUILD_ID="${BUILD_ID:-$(date +%Y%m%d-%H%M%S)}"
IMAGE_NAME="${IMAGE_NAME:-bot4-pr-sync}"
DEPLOYMENT_NAME="${DEPLOYMENT_NAME:-bot4-pr-sync}"
CONTAINER_NAME="${CONTAINER_NAME:-bot4}"
LISTEN_PORT="${LISTEN_PORT:-8089}"
TAG="${IMAGE_NAME}:${BUILD_ID}"

echo "==> build context: ${ROOT}"
echo "==> image name:   ${IMAGE_NAME}"
echo "==> image tag:    ${TAG}"
echo "==> build id:     ${BUILD_ID}"
echo "==> deployment:   ${DEPLOYMENT_NAME}"

grep -q "class PrSyncProcessor" "${ROOT}/bot4/bot4_pr_sync/processor.py" \
  || { echo "ERROR: processor.py missing PrSyncProcessor — source not updated"; exit 1; }
grep -q "cmd_serve" "${ROOT}/bot4/bot4_pr_sync/__main__.py" \
  || { echo "ERROR: __main__.py missing serve command — source not updated"; exit 1; }
grep -q '"serve"' "${ROOT}/bot4/Dockerfile" \
  || { echo "ERROR: Dockerfile CMD is not serve mode — source not updated"; exit 1; }

docker build --no-cache \
  -f "${ROOT}/bot4/Dockerfile" \
  --build-arg "BOT4_BUILD_ID=${BUILD_ID}" \
  -t "${TAG}" \
  "${ROOT}"

echo ""
echo "export BOT4_IMAGE=${TAG}"
echo ""
echo "Import into k3s:"
echo "  docker save ${TAG} | sudo k3s ctr images import -"
echo ""
echo "Rollout (apply full yaml — do NOT only set image):"
if [[ "${DEPLOYMENT_NAME}" == *studio* ]]; then
  echo "  sed \"s|REPLACE_ME_IMAGE|${TAG}|g\" bot4/deploy/bot4-deploy-studio.yaml | kubectl apply -f -"
else
  echo "  sed \"s|REPLACE_ME_IMAGE|${TAG}|g\" bot4/deploy/bot4-deploy.yaml | kubectl apply -f -"
fi
echo "  kubectl -n prow rollout status deployment/${DEPLOYMENT_NAME}"
echo ""
echo "Verify healthz:"
echo "  kubectl -n prow exec deploy/${DEPLOYMENT_NAME} -- python -c \"import os,urllib.request; print(urllib.request.urlopen('http://127.0.0.1:'+os.getenv('BOT4_PORT','${LISTEN_PORT}')+'/healthz').read().decode())\""
