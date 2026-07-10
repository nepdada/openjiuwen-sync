#!/usr/bin/env bash
# Build Bot 2 image from monorepo root. Always uses a unique tag.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BUILD_ID="$(date +%Y%m%d-%H%M%S)"
TAG="bot2-ci-writeback:${BUILD_ID}"

echo "==> build context: ${ROOT}"
echo "==> image tag:    ${TAG}"
echo "==> build id:     ${BUILD_ID}"

grep -q "class HealthServer" "${ROOT}/bot2/bot2_ci_writeback/health.py" \
  || { echo "ERROR: health.py missing — source not updated"; exit 1; }

docker build --no-cache \
  -f "${ROOT}/bot2/Dockerfile" \
  --build-arg "BOT2_BUILD_ID=${BUILD_ID}" \
  -t "${TAG}" \
  "${ROOT}"

echo ""
echo "Import into k3s:"
echo "  docker save ${TAG} | sudo k3s ctr images import -"
echo ""
echo "Rollout:"
echo "  kubectl -n prow set image deployment/bot2-ci-writeback bot2=${TAG}"
echo "  kubectl -n prow rollout status deployment/bot2-ci-writeback"
echo ""
echo "Verify build id:"
echo "  kubectl -n prow exec deploy/bot2-ci-writeback -- python -c \"import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8081/health').read().decode())\""
