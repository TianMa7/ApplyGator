# Changelog

All notable changes to ApplyGator are documented in this file.

## [1.2.0] - 2026-12-03

### Added
- **Structured ATS Metadata Capture:** Upgraded all 5 ATS adapters (`greenhouse`, `lever`, `ashby`, `ultipro`, `workday`) to capture structured `department`, `team`, `employment_type`, `workplace_type`, and compensation (`pay_min`, `pay_max`, `pay_currency`, `pay_period`, `pay_raw`) fields onto `RawJob`.
- **Idempotent SQLite Schema Migration & Closed-Job Expiry:** Added automatic startup migration (`migrate_sqlite_schema`) upgrading existing `v1.1.0` databases in place with zero data loss, plus `is_active` / `missed_sync_count` freshness tracking (`missed_sync_count >= 2` flips `is_active` to `false` while preserving `Saved` and `Applied` user state) and static company `size_tier` (`1-50`, `51-200`, `201-1000`, `1000+`) configuration.
- **Optional `DecisionEnricher` (`gemini-decision-1`) & Hybrid 3-Stage Pipeline:** Added optional `decision` extra (`google-genai>=3.2.0`), lazy-imported `DecisionEnricher` with calibrated internship/term/duration/discipline/workplace thresholds, upgraded deterministic regex extraction (2027 terms, 4/8/12/16-month durations, pay ranges), and selective Stage 2B generative AI escalation with full fallback when unconfigured.
- **Multi-Facet API Filters & `dev re-enrich` CLI:** Extended `GET /api/v1/jobs` with `is_active`, `include_expired`, `is_internship`, `min_internship_probability`, `terms`, `duration_months`, `disciplines`, `workplace_types`, `pay_min`, `pay_period`, and `size_tiers` filters; exposed `size_tier` on `GET /api/v1/companies`; and added `applygator dev re-enrich` for safe in-place backfills.
- **React Multi-Facet Filter Bar, Metadata Badges & Saved Filter Presets:** Regenerated the OpenAPI TypeScript client, added scannable internship/term/duration/discipline/workplace/pay/size-tier/expired badges on job cards and the detail drawer, added multi-select filter chips and status/internship/pay controls, and added `localStorage`-backed **Saved Filter Presets** (`applygator.filterPresets.v1`).

## [1.1.0] - 2026-12-02

### Added
- **Workday CXS ATS Adapter:** Added native `workday` fetcher (`*.myworkdayjobs.com`) supporting CXS pagination (`limit <= 20`), concurrent detail enrichment (`asyncio.Semaphore`), relative/ISO UTC `posted_date` normalization, multi-location deduplication, and HTML stripping.
- **Restart-Aware Per-Company Scheduling:** Upgraded APScheduler to register independent per-company `IntervalTrigger` jobs using `poll_interval_hours` (with `APPLYGATOR_DEFAULT_POLL_INTERVAL_HOURS` fallback), seeded from SQLite `FetchRun` history across restarts with startup stagger and FIFO single-flight queue draining.
- **CLI `dev inspect` Workday Auto-Detection:** Added `*.myworkdayjobs.com` URL parsing (including optional locale segments like `/en-US/` and trailing slashes), `limit=1` CXS API probing, and ready-to-paste `config/companies.yaml` snippet generation.
- **Single-Company Refresh & Schedule Metadata:** Added optional `company_id` query parameter on `POST /api/v1/refresh` (`202` / `404` / `409`), exposed `poll_interval_hours` and live `next_scheduled_run_at` on `GET /api/v1/companies`, and updated the React **Companies & Health** tab with effective cadence, next scheduled run display, and per-company **Sync Now** controls.
- **Expanded Offline E2E Tests & Docs:** Added `workday` as the 6th provider in offline E2E seam tests, added a restart-aware scheduling + single-company refresh E2E seam test, and updated `config/companies.example.yaml` and `README.md`.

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