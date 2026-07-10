#!/usr/bin/env bash
# Build Bot 1 image from monorepo root. Always uses a unique tag.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BUILD_ID="$(date +%Y%m%d-%H%M%S)"
TAG="bot1-pr-mirror:${BUILD_ID}"

echo "==> build context: ${ROOT}"
echo "==> image tag:    ${TAG}"
echo "==> build id:     ${BUILD_ID}"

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
echo "Import into k3s:"
echo "  docker save ${TAG} | sudo k3s ctr images import -"
echo ""
echo "Rollout:"
echo "  kubectl -n prow set image deployment/bot1-pr-mirror bot1=${TAG}"
echo "  kubectl -n prow rollout status deployment/bot1-pr-mirror"
echo ""
echo "Verify build id:"
echo "  kubectl -n prow exec deploy/bot1-pr-mirror -- curl -sS http://127.0.0.1:8080/health"
