#!/usr/bin/env bash
# Build Bot 5 image from monorepo root. Always uses a unique tag.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BUILD_ID="${BUILD_ID:-$(date +%Y%m%d-%H%M%S)}"
IMAGE_NAME="${IMAGE_NAME:-bot5-release-sync}"
CRONJOB_NAME="${CRONJOB_NAME:-bot5-release-sync}"
TAG="${IMAGE_NAME}:${BUILD_ID}"

echo "==> build context: ${ROOT}"
echo "==> image name:   ${IMAGE_NAME}"
echo "==> image tag:    ${TAG}"
echo "==> build id:     ${BUILD_ID}"
echo "==> cronjob:      ${CRONJOB_NAME}"

grep -q "def run_sync" "${ROOT}/bot5/bot5_release_sync/sync_releases.py" \
  || { echo "ERROR: sync_releases.py missing run_sync — source not updated"; exit 1; }
grep -q 'bot5_release_sync' "${ROOT}/bot5/Dockerfile" \
  || { echo "ERROR: Dockerfile CMD is not bot5_release_sync — source not updated"; exit 1; }

docker build --no-cache \
  -f "${ROOT}/bot5/Dockerfile" \
  --build-arg "BOT5_BUILD_ID=${BUILD_ID}" \
  -t "${TAG}" \
  "${ROOT}"

echo ""
echo "export BOT5_IMAGE=${TAG}"
echo ""
echo "Import into k3s:"
echo "  docker save ${TAG} | sudo k3s ctr images import -"
echo ""
echo "Apply / update CronJob image:"
echo "  export BOT5_IMAGE=${TAG}"
echo "  sed \"s|REPLACE_ME_IMAGE|\${BOT5_IMAGE}|g\" bot5/deploy/bot5-cron.yaml | kubectl apply -f -"
echo "  kubectl -n prow set image cronjob/${CRONJOB_NAME} bot5=${TAG}"
