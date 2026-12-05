# Stage 1: Build static React SPA
FROM node:22-slim AS frontend-builder
WORKDIR /app/frontend

COPY frontend/package.json frontend/package-lock.json* ./
RUN if [ -f package-lock.json ]; then npm ci; else npm install; fi

COPY frontend/ ./
RUN npm run build

# Stage 2: Slim runtime (no Playwright)
FROM python:3.12-slim AS slim
WORKDIR /app

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /usr/local/bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH" \
    APPLYGATOR_DATABASE_URL="sqlite+aiosqlite:////app/data/applygator.db" \
    APPLYGATOR_FRONTEND_DIST_DIR="/app/frontend/dist"

# Install locked third-party dependencies first for better layer caching
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project --extra decision

# Copy application source and install the applygator package non-editably
COPY backend/src/ ./backend/src/
RUN uv sync --frozen --no-dev --no-editable --extra decision

COPY --from=frontend-builder /app/frontend/dist ./frontend/dist
COPY config/ ./config/

# Create non-root runtime user and ensure writable /app/data for SQLite WAL
RUN groupadd --gid 1000 appuser \
    && useradd --uid 1000 --gid 1000 --create-home --shell /bin/bash appuser \
    && mkdir -p /app/data \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=3)" || exit 1

CMD ["applygator", "serve", "--host", "0.0.0.0", "--port", "8000"]

# Stage 3: Full runtime (with Playwright + Chromium browser support)
FROM slim AS full

USER root

ENV PLAYWRIGHT_BROWSERS_PATH="/ms-playwright"

RUN DEBIAN_FRONTEND=noninteractive apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends libatomic1 \
    && uv sync --frozen --no-dev --no-editable --extra decision --extra browser \
    && DEBIAN_FRONTEND=noninteractive playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/* \
    && chown -R appuser:appuser /app /ms-playwright

USER appuser
