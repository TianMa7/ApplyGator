# ApplyGator

Self-hosted, single-user job board aggregator that monitors company career pages, normalizes postings into filterable fields, and tracks persistent application status.

## Overview & Key Capabilities

- **Single-worker self-hosted architecture:** Runs FastAPI, APScheduler 3.x (`AsyncIOScheduler`), and the compiled React dashboard in one container.
- **Built-in ATS adapters + browser fallback:** Native public API fetchers for `greenhouse`, `lever`, `ashby`, `ultipro` (UKG Pro), and `workday` (CXS), plus a CSS-selector-driven `custom_browser` fetcher backed by Playwright for JS-rendered career pages.
- **SQLite WAL persistence:** SQLAlchemy 2.1 (`aiosqlite`) with WAL mode, foreign keys enforced, deduplication by `(company_id, external_job_id)` / `(company_id, canonical_url)`, and safe expiration (2 consecutive clean misses + anomaly drop protection).
- **Hybrid 3-stage enrichment:** Stage 1 preserves structured ATS metadata (`employment_type`, `workplace_type`, `department`, `pay_*`) and extracts pay ranges deterministically; Stage 2A runs the required calibrated `gemini-decision-1` `DecisionEnricher` (fail-fast, zero silent fallback, supporting 2027 & `Rolling` start terms, term-aware durations, and 6 engineering disciplines); and Stage 2B selectively batches escalated internships to an optional OpenAI-compatible generative AI endpoint.
- **Live React dashboard:** Server-side SQL multi-facet filtering (status, internship probability, 2027 & `Rolling` start terms, co-op durations, engineering disciplines, workplace mode, pay range, company size tier) and pagination over `/api/v1/jobs`, **Saved Filter Presets** (`localStorage`), persistent user state (`unseen` / `viewed` / `applied` / `dismissed` + `is_saved`), per-company schedule visibility, single-flight manual refresh for all companies or a single company (`202` / `409`), and real-time Server-Sent Events (SSE) progress streaming.

---

## Quick Start with Docker (Recommended)

### 1. Create your configuration

```bash
cp config/companies.example.yaml config/companies.yaml
```

Edit `config/companies.yaml` to add your target companies and set `enabled: true` on the ones you want to monitor.

Create a `.env` file in the repository root with your Gemini API key (required for Stage 2A `DecisionEnricher`) and any optional Stage 2B AI or port settings:

```dotenv
APPLYGATOR_GEMINI_API_KEY=AIza...
APPLYGATOR_DECISION_RPM=15
APPLYGATOR_AI_API_KEY=sk-...
APPLYGATOR_AI_MODEL=gpt-4o-mini
APPLYGATOR_DEFAULT_POLL_INTERVAL_HOURS=6
APPLYGATOR_PORT=8000
```

### 2. Start the container

ApplyGator ships a single full-featured Docker image (`linux/amd64`) with Playwright + Chromium included out of the box.

**Pull the prebuilt private GHCR image (recommended):**

The `ghcr.io/tianma7/applygator` package is **private** on GitHub Container Registry. Log in once with a GitHub Personal Access Token (`read:packages` scope) before pulling:

```bash
echo "$GHCR_TOKEN" | docker login ghcr.io -u TianMa7 --password-stdin
docker compose -f docker/docker-compose.yml pull
docker compose -f docker/docker-compose.yml up -d
```

**Or build locally from source:**

```bash
docker compose -f docker/docker-compose.yml up -d --build
```

> You can also build with Buildx Bake (`docker buildx bake -f docker/docker-bake.hcl local`) or pin a specific version tag via `APPLYGATOR_IMAGE=ghcr.io/tianma7/applygator:1.2.0`.

`docker/docker-compose.yml` configures `shm_size: "1gb"` for headless Chromium stability, persists SQLite WAL files via `./data:/app/data`, and mounts `./config:/app/config:ro` read-only.

### 3. Open the dashboard

- **Dashboard UI:** [http://localhost:8000](http://localhost:8000)
- **Healthcheck endpoint:** [http://localhost:8000/api/v1/health](http://localhost:8000/api/v1/health)

---

## Configuration Reference

### Supported Fetchers (`config/companies.yaml`)

See [`config/companies.example.yaml`](config/companies.example.yaml) for full annotated examples of all 6 providers.

| `fetcher_type` | Target Platform | Canonical `config` Keys | Optional `config` Keys |
| :--- | :--- | :--- | :--- |
| `greenhouse` | Greenhouse Job Board API | `board_token` *(or inferred from `careers_url`)* | — |
| `lever` | Lever Postings API | `site` *(or inferred from `careers_url`)* | `region` (`eu`), `page_size`, `max_pages` |
| `ashby` | Ashby Job Board Posting API | `job_board_name` *(or inferred from `careers_url`)* | — |
| `ultipro` | UKG Pro / UltiPro Recruiting | `host`, `tenant`, `board_id`, `fetch_details` *(default `true`)* | `page_size`, `max_pages` |
| `workday` | Workday CXS Career Portal | `host`, `site`, `tenant` *(defaults to first host label)*, `fetch_details` *(default `true`)* | `max_jobs` *(default `200`)*, `search_text`, `applied_facets` |
| `custom_browser` | JS-rendered custom career pages (Playwright) | `item_selector`, `title_selector`, `link_selector`, `location_selector`, `department_selector`, `employment_type_selector`, `work_type_selector`, `description_selector`, `posted_date_selector`, `id_attribute`, `fetch_detail_pages`, `detail_description_selector` | `wait_for_selector`, `detail_wait_for_selector`, `base_url`, `wait_until`, `timeout_ms` |

### Environment Variables & Settings (`.env` / `config/settings.yaml`)

Settings load in priority order: environment variables (`APPLYGATOR_*`) → `.env` → `config/settings.yaml` (template in [`config/settings.example.yaml`](config/settings.example.yaml)).

| Variable | Default | Description |
| :--- | :--- | :--- |
| `APPLYGATOR_AI_API_KEY` | *(unset)* | Optional API key for Stage 2B batched generative AI enrichment on escalated internships. If unset, Stage 2B is skipped while Stage 1 + Stage 2A still run. |
| `APPLYGATOR_AI_BASE_URL` | `https://api.openai.com/v1` | OpenAI-compatible base URL for batched AI enrichment (e.g., `https://generativelanguage.googleapis.com/v1beta/openai`, OpenRouter, or local Ollama). |
| `APPLYGATOR_AI_MODEL` | `gpt-4o-mini` | Chat-completions model name sent to the AI endpoint. |
| `APPLYGATOR_AI_BATCH_SIZE` | `20` | Maximum number of pending/retryable jobs fetched per enrichment iteration (and upper bound per Stage 2B AI batch). |
| `APPLYGATOR_AI_RPM` | `0` | Optional requests-per-minute pacing limit for Stage 2B `AIEnricher` (`0` = unlimited). |
| `APPLYGATOR_GEMINI_API_KEY` | *(unset)* | **Required for enrichment:** Google Gemini API key powering Stage 2A `DecisionEnricher` (`gemini-decision-1`). Missing key or Decisions API errors fail fast (no silent fallback). |
| `APPLYGATOR_DECISION_MODEL` | `gemini-decision-1` | Calibrated Gemini Decisions API model name used by `DecisionEnricher`. |
| `APPLYGATOR_DECISION_RPM` | `0` | Optional requests-per-minute pacing limit for Stage 2A `DecisionEnricher` (`0` = unlimited; e.g., `15` for Gemini free tier). |
| `APPLYGATOR_INTERNSHIP_PROBABILITY_THRESHOLD` | `0.25` | Minimum calibrated probability required to classify a posting as an internship (ATS `employment_type="intern"` always overrides to `true`). |
| `APPLYGATOR_DEFAULT_POLL_INTERVAL_HOURS` | `6` | Default polling interval in hours used when a company does not set its own `poll_interval_hours`. |
| `APPLYGATOR_DATABASE_URL` | `sqlite+aiosqlite:///data/applygator.db` | SQLAlchemy async database URL (`sqlite+aiosqlite:////app/data/applygator.db` in Docker). |
| `APPLYGATOR_COMPANIES_CONFIG_PATH` | `config/companies.yaml` | Path to the company definitions YAML file. |
| `APPLYGATOR_SETTINGS_CONFIG_PATH` | `config/settings.yaml` | Optional non-secret YAML defaults file. |
| `APPLYGATOR_BROWSER_CONCURRENCY` | `2` | Maximum concurrent Playwright pages allowed by `BrowserBackend`. |
| `APPLYGATOR_ANOMALY_DROP_THRESHOLD` | `0.8` | Freeze job expiration if active count drops by more than this fraction in one run. |
| `APPLYGATOR_ANOMALY_MIN_ACTIVE_JOBS` | `5` | Minimum prior active jobs required before anomaly drop detection activates. |
| `APPLYGATOR_EXPIRATION_MISSED_RUNS` | `2` | Consecutive clean misses required before marking a job `expired`. |
| `APPLYGATOR_FRONTEND_DIST_DIR` | `frontend/dist` | Directory containing the compiled React SPA served at `/`. |
| `APPLYGATOR_PORT` | `8000` | Host port mapped in `docker/docker-compose.yml`. |

> **AI provider compatibility:** Stage 2A `DecisionEnricher` (`google-genai`, core dependency) is required for enrichment and fails fast if `APPLYGATOR_GEMINI_API_KEY` is unset or the Decisions API fails (marking the job `failed` and raising directly). Stage 2B `AIEnricher` is optional and speaks the OpenAI `/chat/completions` JSON contract (defaulting to `https://api.openai.com/v1` and configurable via `APPLYGATOR_AI_BASE_URL` for Gemini, OpenRouter, or local Ollama); when a Stage 2B call fails transiently (e.g., 503), Stage 2A decision fields are still persisted and escalated jobs remain retryable on the next cycle.

> **Per-company polling & on-demand refresh:** Each enabled company runs on its own APScheduler `IntervalTrigger` job using its `poll_interval_hours` override (falling back to `APPLYGATOR_DEFAULT_POLL_INTERVAL_HOURS`). On startup, next run times are seeded from SQLite `FetchRun` history (with staggered startup offsets for overdue or never-run companies), and live `next_scheduled_run_at` timestamps are exposed via `GET /api/v1/companies`. To trigger an immediate sync for all enabled companies, call `POST /api/v1/refresh`; to sync a single company on demand (or via the **Sync Now** button in the Companies & Health tab), call `POST /api/v1/refresh?company_id=<company_id>` (returns `202 Accepted`, `404 Not Found` if unknown, or `409 Conflict` if a sync is already running).

---

## Local Development Setup

### Prerequisites

- Python 3.11+ and [`uv`](https://docs.astral.sh/uv/)
- Node.js 22+ and `npm`

### Backend

```bash
# Install dependencies (add `--extra browser` if using custom_browser)
uv sync

# Optional: install Chromium when using `custom_browser`
uv sync --extra browser
uv run playwright install chromium

# Start the single-worker server (http://localhost:8000)
uv run applygator serve
```

For hot-reload during backend development, invoke Uvicorn directly with the app factory (always keep `--workers 1` so APScheduler and the single-flight lock remain process-local):

```bash
uv run uvicorn applygator.api.app:create_app --factory --host 127.0.0.1 --port 8000 --workers 1 --reload
```

### Frontend

```bash
cd frontend
npm ci
npm run build   # Builds static SPA into frontend/dist (served by FastAPI)
npm run dev     # Starts Vite dev server with hot reload
```

> **Windows PowerShell note:** Use `npm.cmd` (e.g., `npm.cmd ci`, `npm.cmd run build`, `npm.cmd run typecheck`, `npm.cmd run generate-api`) if PowerShell execution policy blocks `npm.ps1`.
>
> Whenever backend Pydantic/FastAPI schemas change, regenerate the TypeScript client with `npm run generate-api` (never hand-edit `frontend/src/api/generated/`).

---

## CLI Reference

All commands run via `uv run applygator ...` (or `applygator ...` inside the container):

| Command | Description |
| :--- | :--- |
| `uv run applygator serve [--host 0.0.0.0] [--port 8000]` | Start the FastAPI server with a single Uvicorn worker (`workers=1`). |
| `uv run applygator dev inspect <careers_url> [--company-id <slug>]` | Fetch a careers page, detect known ATS platforms, and save an offline snapshot under `backend/tests/fixtures/<company_id>/`. |
| `uv run applygator dev dry-run <company_id>` | Run a configured company's fetcher live against its career page without writing to SQLite, validating schema invariants and printing sample jobs. |
| `uv run applygator dev re-enrich [--company-id <id>] [--limit <n>] [--only-missing-decision] [--force]` | Re-run hybrid enrichment and decision classification on existing SQLite jobs in place without re-fetching or duplicating rows. |
| `uv run applygator dev export-openapi <output_path>` | Export FastAPI's `/openapi.json` schema offline without starting the server. |

---

## Adding a New Company or Fetcher (4-Step Contributor Guide)

1. **Inspect & snapshot the careers page:**
   ```bash
   uv run applygator dev inspect https://company.example.com/careers --company-id my_company
   ```
   This detects supported ATS platforms (`greenhouse`, `lever`, `ashby`, `ultipro`, `workday`) and saves an HTML/JSON snapshot under `backend/tests/fixtures/my_company/`.

2. **Configure or implement the fetcher:**
   - **If a supported ATS is detected:** Add a new entry to `config/companies.yaml` (no Python code required).
   - **If no ATS matches:** Either configure `fetcher_type: custom_browser` with CSS selectors, or add a stateless fetcher module under `backend/src/applygator/fetchers/ats/` or `backend/src/applygator/fetchers/custom/` decorated with `@register_fetcher("<fetcher_type>")` that returns `FetchOutcome(jobs=[...], stats=..., error=...)`.

3. **Add offline fixture tests & run verification gates:**
   Add an offline unit test in `backend/tests/fetchers/test_<company_id>.py` using the saved fixture (zero live network calls) and verify lint, types, and tests:
   ```bash
   uv run ruff check backend/
   uv run mypy backend/src/
   uv run pytest backend/tests/
   ```

4. **Run a live dry-run:**
   ```bash
   uv run applygator dev dry-run my_company
   ```
   Confirm it exits with code `0`, reports zero schema invariant violations, and prints sane sample jobs.
