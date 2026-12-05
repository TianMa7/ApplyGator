# syntax=docker/dockerfile:1.7

# Stage 1: Build static React SPA
FROM node:22-slim AS frontend-builder
WORKDIR /app/frontend

COPY frontend/package.json frontend/package-lock.json* ./
RUN --mount=type=cache,target=/root/.npm \
    if [ -f package-lock.json ]; then npm ci; else npm install; fi

COPY frontend/ ./
RUN npm run build

# Stage 2: Full runtime (FastAPI + APScheduler + Playwright Chromium + built SPA)
FROM python:3.12-slim AS runtime
WORKDIR /app

ARG APP_VERSION=dev
ARG VCS_REF=unknown
ARG BUILD_DATE=unknown

LABEL org.opencontainers.image.title="ApplyGator" \
      org.opencontainers.image.description="Self-hosted, single-user job board aggregator" \
      org.opencontainers.image.source="https://github.com/TianMa7/ApplyGator" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.version="${APP_VERSION}" \
      org.opencontainers.image.revision="${VCS_REF}" \
      org.opencontainers.image.created="${BUILD_DATE}"

COPY --from=ghcr.io/astral-sh/uv:0.13.12 /uv /uvx /usr/local/bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_CACHE_DIR="/root/.cache/uv" \
    PATH="/app/.venv/bin:$PATH" \
    PLAYWRIGHT_BROWSERS_PATH="/ms-playwright" \
    APPLYGATOR_DATABASE_URL="sqlite+aiosqlite:////app/data/applygator.db" \
    APPLYGATOR_FRONTEND_DIST_DIR="/app/frontend/dist"

# Install locked third-party dependencies (including Playwright) first for layer caching
COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project --extra browser

# Install Chromium and OS dependencies before copying app source so code edits keep this layer cached
RUN DEBIAN_FRONTEND=noninteractive apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends libatomic1 \
    && DEBIAN_FRONTEND=noninteractive playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/*

# Copy application source and install the applygator package non-editably
COPY backend/src/ ./backend/src/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable --extra browser

COPY --from=frontend-builder /app/frontend/dist ./frontend/dist
COPY config/ ./config/

# Create non-root runtime user and ensure writable /app/data for SQLite WAL
RUN groupadd --gid 1000 appuser \
    && useradd --uid 1000 --gid 1000 --create-home --shell /bin/bash appuser \
    && mkdir -p /app/data \
    && chown -R appuser:appuser /app /ms-playwright

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=3)" || exit 1

CMD ["applygator", "serve", "--host", "0.0.0.0", "--port", "8000"]
