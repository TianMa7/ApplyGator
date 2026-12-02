# Changelog

All notable changes to ApplyGator are documented in this file.

## [1.0.0] - 2026-12-01

### Added
- **ATS Fetchers:** Added `greenhouse`, `lever`, `ashby`, and `ultipro` adapters with canonical URL normalization, UTC `posted_date` parsing, multi-location formatting, and clean HTML-to-text conversion.
- **Custom Browser Fetcher:** Added `custom_browser` (`selectolax` + `PlaywrightBrowserBackend`) with lazy singleton Chromium reuse, `asyncio.Lock` / `asyncio.Semaphore` concurrency control, isolated per-fetch `BrowserContext` teardown, and CLI dry-run cleanup.
- **Storage & Orchestration:** Added SQLAlchemy SQLite WAL persistence, `StorageRepository` deduplication preserving user `is_saved` and `status` fields, `SyncOrchestrator` single-flight locking, `EventBus` SSE lifecycle streaming, and ordered FastAPI lifespan shutdown (`APScheduler` - `SyncOrchestrator` - `PlaywrightBrowserBackend` - SQLAlchemy engine).
- **Enrichment:** Added two-stage `EnrichmentPipeline` combining deterministic rules with optional OpenAI-compatible `AIEnricher` and retry recovery after provider outages.
- **API & Dashboard:** Added FastAPI `/api/v1/*` endpoints (`/health`, `/jobs`, `/jobs/{id}`, `/refresh`, `/refresh/events`, `/fetch-runs`) and a React + Vite + TypeScript UI with server-side filtering, pagination, detail drawer, and company health status views.
- **CLI Tooling:** Added `applygator serve`, `dev inspect`, `dev dry-run`, and `dev export-openapi`.

### Infrastructure & Packaging
- Added multi-stage `docker/Dockerfile` (`slim` and `full` targets) managed with `uv`, running as non-root `appuser` with `libatomic1`, `/ms-playwright` ownership, and `/api/v1/health` healthcheck.
- Added `docker/docker-compose.yml` with `BUILD_TARGET` switching, `shm_size: "1gb"`, `./data:/app/data` persistence, and read-only `./config:/app/config:ro` mounts.
- Added `.gitattributes` (LF normalization) and hardened `.dockerignore` to exclude local configs, SQLite files, and build artifacts.

### Testing & Documentation
- Added 91 offline tests including `backend/tests/test_integration_e2e.py` covering multi-provider ingestion, AI outage recovery, per-company fault isolation, deduplication, API projection/filtering, SSE concurrency locking, and lifespan teardown.
- Added self-hosting `README.md` and 5-provider `config/companies.example.yaml` template.