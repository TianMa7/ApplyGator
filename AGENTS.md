# AGENTS.md — AI Coding Guidelines for ApplyGator

Read `ARCHITECTURE.md` before making structural changes. This repo is primarily AI-coded; follow these rules strictly to prevent drift, silent scraper breaks, and version mismatches.

## 1. Pinned Stack & Anti-Hallucination Rules

- **Python 3.11+ managed with `uv`.** Never use raw `pip` commands in scripts or docs; use `uv add` / `uv run`.
- **SQLAlchemy 2.1 (`sqlalchemy[asyncio]>=2.1`) + `aiosqlite`:**
  - Always use 2.x mapped syntax (`Mapped[...]`, `mapped_column(...)`, `select(...)`). Never use legacy `session.query()`.
  - SQLAlchemy 2.1 does not bundle `greenlet` by default; keep `sqlalchemy[asyncio]` explicit in `pyproject.toml`.
  - Enable SQLite `PRAGMA journal_mode=WAL` and `PRAGMA foreign_keys=ON` on engine connect.
- **Scraping (`curl_cffi` + `selectolax`):**
  - Use `curl_cffi` (async session) for HTTP—**do not** mix in `requests` or `httpx` inside fetchers.
  - Let `curl_cffi` manage `User-Agent` and `sec-ch-ua*` headers automatically when impersonating a browser; do not manually override partial fingerprint headers.
  - Use **`selectolax`** (`HTMLParser` / `LexborHTMLParser`) for HTML parsing—**never** install or import `selectorlib`.
  - Wrap Playwright / Crawl4AI calls behind `core.browser.BrowserBackend` and acquire the shared `asyncio.Semaphore` so browser fetches stay bounded.
- **APScheduler (`>=3.11,<4`):**
  - Stay on stable `3.x` (`AsyncIOScheduler`). Do not generate `4.0` alpha APIs.
  - Always configure `max_instances=1`, `coalesce=True`, and an explicit `misfire_grace_time`.
  - Assume **one** Uvicorn worker. Offload heavy synchronous parsing via `asyncio.to_thread(...)` so the shared event loop stays responsive.

## 2. Hard Architectural Boundaries

- **Single Database Gateway:** Only `core/storage` may import SQLAlchemy `AsyncSession` or execute SQL. Fetchers, enrichers, and FastAPI routes must call repository methods.
- **Strict Fetcher Contract:**
  - Fetchers accept `CompanyConfig` and return `FetchOutcome(jobs: list[RawJob], stats: FetchStats, error: str | None)`.
  - Fetchers must **never** call AI APIs, write to SQLite, or normalize `role`/`duration`. Keep them pure and stateless.
- **Deduplicate Before Enrichment:** Never invoke the AI enricher directly inside a fetcher or on already-enriched jobs whose `description_hash` is unchanged.
- **Identity & Expiration Safety:**
  - Match jobs by `(company_id, external_job_id)` with fallback to `(company_id, canonical_url)`. Never match by title/location equality.
  - Never mark jobs `expired` if `FetchOutcome.error` is set or if an anomaly drop (>80% when prior active >5) triggers.
- **API & Frontend Sync:**
  - All backend routes live under `/api/v1/...` with explicit Pydantic v2 request/response models.
  - Never hand-write TypeScript interfaces for API responses in `frontend/`. Regenerate the client from FastAPI's `/openapi.json` (`@hey-api/openapi-ts`) whenever a schema changes.
  - Keep `frontend/` filtering server-side (query params to `/api/v1/jobs`); do not fetch all jobs or raw descriptions into client memory for list views.

### Contract Change Protocol (Parallel Waves)

- Never modify `core/schemas.py`, `fetchers/base.py`, `core/storage/repository.py`, or shared API routes while working on a scoped track.
- If a contract is missing a field, uses the wrong type, or blocks your task, DO NOT hack around it (no untyped dicts, extra JSON blobs, or client-side shims).
- Stop or finish the non-blocked parts and output a `CONTRACT_CHANGE_REQUEST` listing:
  1. Target file and symbol
  2. Additive vs. Breaking
  3. Exact proposed change and why it is needed

## 3. Workflow: Adding a New Company

1. **Inspect first:** Run `uv run applygator dev inspect <careers_url>` to check for a known ATS and save an HTML/JSON snapshot under `backend/tests/fixtures/<company_id>/`.
2. **Prefer ATS config:** If a supported ATS is detected, add an entry to `config/companies.yaml`—do **not** write a custom Python fetcher.
3. **Custom fetcher (only if no ATS matches):**
   - Create one file in `backend/src/applygator/fetchers/custom/<company_id>.py` decorated with `@register_fetcher("<company_id>")`.
   - Inherit from the appropriate base template in `fetchers/` and parse strictly into `RawJob`.
4. **Mandatory Verification Gates (before marking done):**
   - Write an offline unit test in `backend/tests/fetchers/test_<company_id>.py` running against the saved fixture snapshot (zero live network calls in `pytest`).
   - Assert schema invariants: non-empty `title`, valid absolute `canonical_url`, and unique job keys within the snapshot.
   - Run a live dry-run (`uv run applygator dev dry-run <company_id>`) and report total job count, pages traversed, and 3 sample parsed jobs to the user for quick sanity-checking.

## 4. Verification Commands

Run these before concluding any implementation task:

```bash
# Backend lint, types, and offline tests
uv run ruff check backend/
uv run mypy backend/src/
uv run pytest backend/tests/

# Frontend OpenAPI sync + typecheck (when API or UI changes)
cd frontend && npm run generate-api && npm run typecheck && npm run build
```

## 5. Style & Contribution Rules

- Keep PRs/changes scoped to one architectural box at a time.
- If a change requires relaxing a constraint in `ARCHITECTURE.md`, flag the trade-off explicitly to the user before editing code.
- Never commit API keys, local SQLite databases (`*.db*`), or real personal `config/companies.yaml` files—update `*.example.yaml` instead.