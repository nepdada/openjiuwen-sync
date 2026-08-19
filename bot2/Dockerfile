# Build context: repo root (github-gitcode-pr/), not bot2/ alone.
#   docker build -f bot2/Dockerfile -t bot2-ci-writeback:TAG .
FROM python:3.12-slim-bookworm

ARG BOT2_BUILD_ID=unknown
ENV BOT2_BUILD_ID=${BOT2_BUILD_ID}

WORKDIR /app

COPY GitCode-API /app/GitCode-API
COPY shared /app/shared
COPY bot2 /app/bot2

ENV PYTHONPATH=/app
ENV BOT2_DATA_DIR=/data/bot2

RUN pip install --no-cache-dir -e /app/GitCode-API -e /app/bot2

RUN mkdir -p /data/bot2 \
    && chown -R nobody:nogroup /data/bot2

USER nobody
EXPOSE 8081

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8081/health')"

CMD ["python", "-m", "bot2_ci_writeback", "serve"]
