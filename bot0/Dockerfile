# Build context: repo root (github-gitcode-pr/), not bot0/ alone.
#   docker build -f bot0/Dockerfile -t bot0-gitcode-sync:TAG .
FROM python:3.12-slim-bookworm

ARG BOT0_BUILD_ID=unknown
ENV BOT0_BUILD_ID=${BOT0_BUILD_ID}

RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY GitCode-API /app/GitCode-API
COPY shared /app/shared
COPY bot0 /app/bot0

ENV PYTHONPATH=/app
ENV BOT0_DATA_DIR=/data/bot0
ENV BOT0_LISTEN_PORT=8082

RUN pip install --no-cache-dir -e /app/GitCode-API -e /app/bot0

RUN mkdir -p /data/bot0 \
    && chown -R nobody:nogroup /data/bot0

USER nobody
EXPOSE 8082

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:'+os.getenv('BOT0_LISTEN_PORT','8082')+'/health')"

CMD ["python", "-m", "bot0_gitcode_sync", "serve"]
