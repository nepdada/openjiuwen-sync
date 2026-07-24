# Build context: repo root, not bot4/ alone.
#   docker build -f bot4/Dockerfile -t bot4-pr-sync:TAG .
FROM python:3.12-slim-bookworm

ARG BOT4_BUILD_ID=unknown
ENV BOT4_BUILD_ID=${BOT4_BUILD_ID}

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

COPY GitCode-API /app/GitCode-API
COPY shared /app/shared
COPY bot4 /app/bot4

ENV PYTHONPATH=/app
ENV BOT4_DATA_DIR=/data/bot4
ENV BOT4_HOST=0.0.0.0
ENV BOT4_PORT=8087

RUN pip install --no-cache-dir -e /app/GitCode-API -e /app/bot4

RUN mkdir -p /data/bot4 \
    && chown -R nobody:nogroup /data/bot4

USER nobody
EXPOSE 8087

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:'+os.getenv('BOT4_PORT','8087')+'/healthz')"

CMD ["python", "-m", "bot4_pr_sync", "serve"]
