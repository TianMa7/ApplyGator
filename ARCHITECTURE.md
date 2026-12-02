# ApplyGator Architecture (v1)

Self-hosted, single-user job board aggregator that monitors company career pages, normalizes postings into filterable fields, and tracks persistent application status.

## 1. Scope & Constraints

- **In scope (v1):** Scheduled + on-demand company polling; server-side SQL filtering (role, position type, location, work type, duration); persistent application tracking; single-container Docker self-hosting; paid AI API support via user-supplied key.
- **Out of scope (v1):** Multi-user auth, auto-applying, mobile app, and direct integration with external projects (reserved for future consumption via `/api/v1`).
- **Design priority:** Primarily AI-coded repository—favor strict typed contracts, narrow module boundaries, and offline deterministic tests over clever abstractions.

## 2. System Overview

```text
                       ┌───────────────────────────────┐
                       │   Dev Tools (CLI / Offline)   │
                       │ URL -> ATS detect + snapshot  │
                       └───────────────┬───────────────┘
                                       │ config or custom fetcher + fixture
                                       ▼
[ APScheduler 3.x ] -> [ Runner + Single-Flight Lock ] -> [ Fetchers (ATS / Custom) ]
        ▲                              │                           │ list[RawJob]
        │ manual refresh / SSE         │                           ▼
[ React SPA (Vite) ] <-- /api/v1 --> [ FastAPI ] --> [ Core Storage (SQLAlchemy 2.1) ]
                                                            │       ▲
                                           pending raw jobs │       │ normalized fields
                                                            ▼       │
                                                  [ Normalizer / Enricher ]
                                                  (rules first + batched AI)
```

## 3. Core Entities & State Model

| Entity | Identity / Key | Key Fields & Lifecycle |
| :--- | :--- | :--- |
| **`Company`** | `id` (slug, e.g. `acme_corp`) | `name`, `careers_url`, `fetcher_type`, `config_json`, `enabled`, `poll_interval_hours`. |
| **`Job`** | Unique on `(company_id, external_job_id)`, fallback `(company_id, canonical_url)` | **Raw:** `canonical_url`, `raw_description`, `description_hash`, `first_seen_at`, `last_seen_at`.<br>**Normalized:** `title`, `role`, `position_type`, `location`, `work_type`, `duration`, `posted_date`.<br>**Company state:** `active` / `expired` + `missed_runs` counter.<br>**User state:** `status` (`unseen`, `viewed`, `applied`, `dismissed`) + independent `is_saved` bool (`NEW` badge is derived in UI from `first_seen_at` + `unseen`).<br>**Pipeline state:** `enrichment_status` (`pending`, `done`, `failed`). |
| **`FetchRun`** | Auto-increment `id` | `company_id`, `started_at`, `finished_at`, `status` (`success`, `failed`, `anomaly_detected`), `jobs_found`, `new_jobs`, `error_message`. |

## 4. Core Flows & Resilience Rules

1. **Two-Stage Write Path (Deduplicate Before AI):**
   - **Stage 1 (Fetch & Sync):** Runner executes each company independently (one failure never blocks others). Fetcher returns `FetchOutcome(jobs: list[RawJob], stats, errors)`. Storage upserts existing jobs in place and inserts genuinely new jobs with `enrichment_status = pending`.
   - **Stage 2 (Enrich):** Enricher pulls `pending` jobs, applies deterministic regex/keyword rules first, and sends only missing/ambiguous fields in batches to the AI API. If the AI API fails, jobs remain visible in the UI and retry next cycle.
2. **Safe Expiration:** Never expire jobs on a failed or partial fetch. Require **2 consecutive clean misses** to flip `active -> expired`. If a company with >5 active jobs drops by >80% in one run, freeze expiration and log `anomaly_detected`.
3. **Read & Action Path:** All filtering and pagination execute server-side in SQLite (WAL mode). List endpoints return lightweight summary columns; full descriptions load on demand. User actions update single columns atomically.
4. **Concurrency & Live Refresh:** A backend single-flight `asyncio` lock prevents overlapping scheduled and manual runs (`409` if already running). Manual "Refresh Now" runs asynchronously and streams progress via Server-Sent Events (SSE).

## 5. Tech Stack & Packaging

| Layer | Choice | Key Notes |
| :--- | :--- | :--- |
| **Storage** | SQLite (WAL) + SQLAlchemy 2.1 (`sqlalchemy[asyncio]`, `aiosqlite`) | Single file mounted at `/app/data`; ORM keeps future Postgres migration clean. |
| **Scraping** | `curl_cffi` + `selectolax`; optional local Playwright / Crawl4AI | Shared HTTP wrapper for TLS spoofing; browser engines hidden behind a `BrowserBackend` interface guarded by `asyncio.Semaphore`. |
| **Scheduling** | `APScheduler` (`>=3.11,<4`) + `asyncio` lock | Single Uvicorn worker; `max_instances=1`, `coalesce=True`. |
| **API & UI** | FastAPI (`/api/v1`) + React (Vite, TypeScript) | TypeScript SDK auto-generated from `/openapi.json` via `@hey-api/openapi-ts`. |
| **Docker** | Single multi-stage `Dockerfile` (`--target slim` & `--target full`) | Node builds static SPA and is discarded; FastAPI serves static assets. `:full` adds Playwright/Crawl4AI (`shm_size: 1gb`). |

## 6. Repository Layout

```text
applygator/
├── config/                 # User YAML configs (companies.yaml, settings.yaml)
├── backend/
│   ├── src/applygator/
│   │   ├── core/           # Models, Pydantic schemas, repository, HTTP wrapper, BrowserBackend
│   │   ├── fetchers/       # ats/ (core templates) and custom/ (auto-discovered plugins)
│   │   ├── enricher/       # Deterministic rules + batched AI enrichment
│   │   ├── runner/         # APScheduler, single-flight lock, orchestration, SSE events
│   │   ├── devtools/       # CLI helpers: ATS detector, snapshot saver, --dry-run
│   │   └── api/            # FastAPI app, /api/v1 routes, static SPA mount
│   └── tests/fixtures/     # Frozen HTML/JSON snapshots for offline fetcher tests
├── frontend/               # React + Vite + generated OpenAPI client
├── docker/                 # Multi-stage Dockerfile + docker-compose.yml
├── ARCHITECTURE.md
└── AGENTS.md
```