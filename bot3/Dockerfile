# Build context: repo root (github-gitcode-pr/), not bot3/ alone.
#   docker build -f bot3/Dockerfile -t bot3-issue-sync:TAG .
FROM python:3.12-slim-bookworm

ARG BOT3_BUILD_ID=unknown
ENV BOT3_BUILD_ID=${BOT3_BUILD_ID}

WORKDIR /app

COPY GitCode-API /app/GitCode-API
COPY shared /app/shared
COPY bot3 /app/bot3

ENV PYTHONPATH=/app
ENV BOT3_DATA_DIR=/data/bot3
ENV BOT3_HOST=0.0.0.0
ENV BOT3_PORT=8085

RUN pip install --no-cache-dir -e /app/GitCode-API -e /app/bot3

RUN mkdir -p /data/bot3 \
    && chown -R nobody:nogroup /data/bot3

USER nobody
EXPOSE 8085

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:'+os.getenv('BOT3_PORT','8085')+'/healthz')"

CMD ["python", "-m", "bot3_issue_sync", "serve"]
