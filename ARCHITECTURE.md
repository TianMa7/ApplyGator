# ApplyGator Architecture

Self-hosted, single-user job board aggregator that monitors company career pages, classifies and normalizes postings into multi-facet filterable fields, and tracks persistent application status.

## 1. Scope & Constraints

- **In scope:** Scheduled (per-company) + on-demand company polling; server-side SQL multi-facet filtering (`is_active`, `is_internship` + probability, start terms incl. `Rolling`, co-op durations, engineering disciplines, workplace mode, country `CA`/`US`/`Other`, US citizen/ITAR exclusion, pay range, company size tier, location); persistent application tracking; single-container Docker self-hosting; required Gemini Decisions API (`gemini-decision-1`) + optional OpenAI-compatible Stage 2B AI enrichment.
- **Out of scope:** Multi-user auth, auto-applying, mobile app, and direct integration with external projects (reserved for future consumption via `/api/v1`).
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
                                                  [ 3-Stage Enricher ]
                                                  (ATS/pay -> Decision -> opt AI)
```

## 3. Core Entities & State Model

| Entity | Identity / Key | Key Fields & Lifecycle |
| :--- | :--- | :--- |
| **`Company`** | `id` (slug, e.g. `acme_corp`) | `name`, `careers_url`, `fetcher_type`, `config_json`, `enabled`, `poll_interval_hours`, `size_tier` (`1-50`, `51-200`, `201-1000`, `1000+`). |
| **`Job`** | Unique on `(company_id, external_job_id)`, fallback `(company_id, canonical_url)` | **Raw:** `canonical_url`, `raw_description`, `description_hash`, `first_seen_at`, `last_seen_at`, `posted_date`.<br>**ATS & Normalized:** `title`, `location`, `department`, `team`, `employment_type`, `workplace_type`, `pay_min`, `pay_max`, `pay_currency`, `pay_period`, `pay_raw`.<br>**Decision (`gemini-decision-1`):** `is_internship`, `internship_probability`, `internship_terms_json` (`Winter 2027`, `Summer 2027`, `Fall 2027`, `Rolling`), `duration_months_json` (`4`, `8`, `12`, `16`), `disciplines_json`, `country` (`CA`, `US`, `Other`), `us_citizen_required`, `decision_model_version`.<br>**Company state:** `company_state` (`active` / `expired`), `is_active`, `missed_runs`, `missed_sync_count`.<br>**User state:** `status` (`unseen`, `viewed`, `applied`, `dismissed`) + independent `is_saved` bool (`NEW` badge is derived in UI from `unseen`).<br>**Pipeline state:** `enrichment_status` (`pending`, `done`, `failed`). |
| **`FetchRun`** | Auto-increment `id` | `company_id`, `started_at`, `finished_at`, `status` (`success`, `failed`, `anomaly_detected`), `jobs_found`, `new_jobs`, `error_message`. |

## 4. Core Flows & Resilience Rules

1. **Two-Stage Write Path (Deduplicate Before Enrichment):**
   - **Stage 1 (Fetch & Sync):** Runner executes each company independently (one failure never blocks others). Fetcher returns `FetchOutcome(jobs: list[RawJob], stats, error)`. Storage upserts existing jobs in place and inserts genuinely new (or description-changed) jobs with `enrichment_status = pending`.
   - **Stage 2 (3-Stage Enrichment Pipeline):** Pulls `pending`/`failed` jobs in chunks of `ai_batch_size`:
     - **Stage 1 (Deterministic ATS, Pay Rules & Pre-Gate):** Preserves structured ATS metadata (`workplace_type`, `pay_*`, `employment_type`), extracts pay ranges deterministically, and runs a high-recall pre-gate (`should_skip_decision_pregate`) that fast-skips Stage 2A (`decision_model_version = "stage1-pregate"`) only for obvious senior/leadership roles with zero student/intern/co-op/campus signals and non-intern ATS `employment_type`.
     - **Stage 2A (Required `DecisionEnricher` — `gemini-decision-1`):** Evaluates 20 calibrated atomic questions (internship probability, 2027/Rolling start terms, term-aware 4/8/12/16m durations, 6 engineering disciplines, workplace mode, country `CA`/`US`/`Other`, US citizen/ITAR requirement, and Stage 2B escalation flags), paced by `decision_rpm`. **Fail-fast with zero silent fallback:** if `APPLYGATOR_GEMINI_API_KEY` is missing or the Decisions API fails, the job is marked `failed` (retryable) and the error is raised directly.
     - **Stage 2B (Optional `AIEnricher`):** Batched OpenAI-compatible extraction (paced by `ai_rpm`) triggered selectively when Stage 2A escalates an internship with missing pay or specific dates. If Stage 2B fails transiently, Stage 2A fields are still persisted and escalated jobs stay `failed` for retry.
2. **Safe Expiration:** Never expire jobs on a failed or partial fetch. Require **2 consecutive clean misses** to flip `active -> expired`. If a company with >5 active jobs drops by >80% in one run, freeze expiration and log `anomaly_detected`.
3. **Read & Action Path:** All filtering and pagination execute server-side in SQLite (WAL mode). List endpoints return lightweight summary columns; full descriptions load on demand. User actions update single columns atomically.
4. **Concurrency & Live Refresh:** A backend single-flight `asyncio` lock prevents overlapping scheduled and manual runs (`409` if already running). Manual "Refresh Now" runs asynchronously and streams progress via Server-Sent Events (SSE).

## 5. Tech Stack & Packaging

| Layer | Choice | Key Notes |
| :--- | :--- | :--- |
| **Storage** | SQLite (WAL) + SQLAlchemy 2.1 (`sqlalchemy[asyncio]`, `aiosqlite`) | Single file mounted at `/app/data`; ORM keeps future Postgres migration clean. |
| **Scraping** | `curl_cffi` + `selectolax`; optional local Playwright / Crawl4AI | Shared HTTP wrapper for TLS spoofing; browser engines hidden behind a `BrowserBackend` interface guarded by `asyncio.Semaphore`. |
| **Scheduling** | `APScheduler` (`>=3.11,<4`) + `asyncio` lock | Single Uvicorn worker; `max_instances=1`, `coalesce=True`. |
| **Enrichment** | `google-genai` (`gemini-decision-1`) + optional OpenAI-compatible Stage 2B | Core dependency (`google-genai>=3.2.0`), fail-fast Stage 2A decisions, monotonic-clock RPM rate limiting (`decision_rpm` / `ai_rpm`). |
| **API & UI** | FastAPI (`/api/v1`) + React (Vite, TypeScript) | TypeScript SDK auto-generated from `/openapi.json` via `@hey-api/openapi-ts`. |
| **Docker** | Single multi-stage `Dockerfile` (`runtime` full image with Playwright Chromium) | Node builds static SPA and is discarded; FastAPI serves static assets alongside Playwright Chromium (`shm_size: 1gb`). Published to GHCR (`linux/amd64`) via GitHub Actions. |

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