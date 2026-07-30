# Build context: repo root, not bot5/ alone.
#   docker build -f bot5/Dockerfile -t bot5-release-sync:TAG .
FROM python:3.12-slim-bookworm

ARG BOT5_BUILD_ID=unknown
ENV BOT5_BUILD_ID=${BOT5_BUILD_ID}

WORKDIR /app

COPY GitCode-API /app/GitCode-API
COPY shared /app/shared
COPY bot5 /app/bot5

ENV PYTHONPATH=/app

RUN pip install --no-cache-dir -e /app/GitCode-API -e /app/bot5

USER nobody

CMD ["python", "-m", "bot5_release_sync"]
