# Build context: repo root (github-gitcode-pr/), not bot1/ alone.
#   docker build -f bot1/Dockerfile -t bot1-pr-mirror:TAG .
FROM python:3.12-slim-bookworm

# Pass at build time: docker build --build-arg BOT1_BUILD_ID=$(date +%Y%m%d-%H%M%S) ...
ARG BOT1_BUILD_ID=unknown
ENV BOT1_BUILD_ID=${BOT1_BUILD_ID}

RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY GitCode-API /app/GitCode-API
COPY shared /app/shared
COPY bot1 /app/bot1

ENV PYTHONPATH=/app
ENV BOT1_DATA_DIR=/data/bot1

RUN pip install --no-cache-dir -e /app/GitCode-API -e /app/bot1

RUN mkdir -p /data/bot1 \
    && chown -R nobody:nogroup /data/bot1

USER nobody
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health')"

CMD ["python", "-m", "bot1_pr_mirror", "serve"]
