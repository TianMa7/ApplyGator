# Stage 1: Build static React SPA
FROM node:22-slim AS frontend-builder
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json* ./
RUN npm install
COPY frontend/ ./
RUN npm run build

# Stage 2: Slim runtime (no Playwright)
FROM python:3.12-slim AS slim
WORKDIR /app

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

COPY pyproject.toml README.md ./
COPY backend/ ./backend/
RUN uv sync --no-dev --no-editable

COPY --from=frontend-builder /app/frontend/dist ./frontend/dist
COPY config/ ./config/

ENV APPLYGATOR_DATABASE_URL="sqlite+aiosqlite:////app/data/applygator.db"
ENV APPLYGATOR_FRONTEND_DIST_DIR="/app/frontend/dist"

EXPOSE 8000
CMD ["uv", "run", "--no-dev", "applygator", "serve", "--host", "0.0.0.0", "--port", "8000"]

# Stage 3: Full runtime (with Playwright browser support)
FROM slim AS full
RUN uv sync --no-dev --no-editable --extra browser \
    && uv run --no-dev playwright install --with-deps chromium
