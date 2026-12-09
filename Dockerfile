# Multi-stage multi-arch (linux/arm64 + linux/amd64) build for RepoGraph
FROM python:3.12-slim AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /build

RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml README.md ./
COPY src ./src

RUN pip install --upgrade pip \
    && pip wheel --wheel-dir /wheels .


FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    REPOGRAPH_PUBLIC_MODE=true \
    REPOGRAPH_CACHE_DIR=/data/cache \
    REPOGRAPH_DB_PATH=/data/cache/default.db \
    REPOGRAPH_SEED_CACHE_DIR=/opt/repograph/seed_cache

WORKDIR /app

COPY --from=builder /wheels /wheels
RUN pip install --no-index --find-links=/wheels repograph \
    && rm -rf /wheels

RUN groupadd --system repograph \
    && useradd --system --gid repograph --home-dir /app --create-home repograph \
    && mkdir -p /data/cache /opt/repograph/seed_cache \
    && chown -R repograph:repograph /app /data/cache /opt/repograph/seed_cache

USER repograph

ARG PREWARM_SHOWCASE=true
RUN if [ "$PREWARM_SHOWCASE" = "true" ]; then \
        repograph prewarm --cache-dir /opt/repograph/seed_cache \
        || echo "Prewarm skipped or partial"; \
    fi

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import os, sys, urllib.request; port = os.environ.get('PORT', '8000'); sys.exit(0 if urllib.request.urlopen(f'http://127.0.0.1:{port}/api/healthz', timeout=3).status == 200 else 1)"]

# Single worker keeps in-process SnapshotCache leases and SlidingWindowRateLimiter consistent.
CMD ["sh", "-c", "exec uvicorn repograph.api.app:create_app --factory --host 0.0.0.0 --port ${PORT:-8000} --workers 1"]
