# ApplyGator — Open Items Board

Project tracking board for planned improvements, cleanup tasks, and upcoming features.

## Summary

| ID | Item | Area | Status | Priority |
| :--- | :--- | :--- | :--- | :--- |
| `OI-001` | Docker CI/CD workflow (local/scalable) | Infra / DevOps | Done | Medium |
| `OI-002` | Remove legacy features (including deprecating `role`) | Cleanup / Tech Debt | Done | Medium |
| `OI-003` | Smart filters: Combine 4 months + term & add Rolling internships | Enrichment / Filtering | Done | Medium |
| `OI-004` | Stage 1 pre-gate before `DecisionEnricher` (skip obvious non-internships) | Enrichment / Cost | Open | Medium |
| `OI-005` | Core decisions & filters: Country (`CA`/`US`/`Other`) and US Citizen required | Enrichment / API / UI | Open | Medium |

---

## Open

### `OI-004` — Stage 1 pre-gate before `DecisionEnricher`
- **Area:** Enrichment / Cost
- **Status:** Open
- **Goal:** Avoid sending obvious global non-internship roles at multinational companies (e.g., Senior/Staff/Director/Manager postings with zero intern/co-op/student/campus signals) to `DecisionEnricher`, reducing API usage and `decision_rpm` pressure while preserving high recall for internships.
- **Notes / Scope:**
  - Add a high-recall Stage 1 pre-gate that only fast-skips Stage 2A when title + department contain zero student/intern/co-op/campus signals and clearly indicate a senior/permanent role (and ATS `employment_type` is not `intern`).
  - Route all ambiguous, student, co-op, or ATS-intern postings to `DecisionEnricher` as usual.

### `OI-005` — Core decisions & filters: Country (`CA`/`US`/`Other`) and US Citizen required
- **Area:** Enrichment / API / UI
- **Status:** Open
- **Goal:** Add two new decision-model-only fields (`country`: `CA` / `US` / `Other`, and `us_citizen_required`: `bool`) powered strictly by `DecisionEnricher` with zero regex/rule fallback.
- **Notes / Scope:**
  - Add `country` (`choice`: `CA`, `US`, `Other`) and `us_citizen_required` (`noul` / boolean, e.g., ITAR/EAR/US citizenship/security clearance requirements) to `APPLYGATOR_QUESTIONS` in `DecisionEnricher`.
  - Add SQLite columns via idempotent migration, expose on `JobSummary`/`JobDetail`, add `/api/v1/jobs` query filters (`countries`, `exclude_us_citizen_required` / `us_citizen_required`), regenerate OpenAPI client, and surface badges + filter chips in the React UI.

---

## In Progress

_None yet._

---

## Done

### `OI-001` — Docker CI/CD workflow (local/scalable)
- **Area:** Infra / DevOps
- **Status:** Done
- **Summary:**
  - Simplified `docker/Dockerfile` to a single full-only `runtime` image (Playwright + Chromium included) with BuildKit cache mounts (`npm` and `uv`), pinned `uv` image (`0.13.12`), optimal Chromium layer caching before app source copies, and standard OCI labels.
  - Updated `docker/docker-compose.yml` to support both pulling prebuilt GHCR images (`ghcr.io/tianma7/applygator:latest`) and local builds (`--build`), and added `docker/docker-bake.hcl` for consistent Buildx builds.
  - Added `.github/workflows/ci.yml` (backend `ruff`/`mypy`/`pytest` + frontend OpenAPI drift check, `typecheck`, and `build`) and `.github/workflows/docker.yml` (`linux/amd64` BuildKit build with GHA layer cache, live container smoke test for `/api/v1/health`, SPA `/`, and Playwright Chromium launch, plus GHCR publishing on `main` and `v*` tags).

### `OI-002` — Remove legacy features & enforce fail-fast `DecisionEnricher`
- **Area:** Cleanup / Tech Debt
- **Status:** Done
- **Summary:**
  - Moved `google-genai>=3.2.0` to core dependencies in `pyproject.toml` and removed `--extra decision` from `docker/Dockerfile`.
  - Removed all silent fallback paths in `DecisionEnricher` and `EnrichmentPipeline`: missing `APPLYGATOR_GEMINI_API_KEY`, missing `google-genai`, or Decisions API errors now fail fast by marking the job `FAILED` and raising directly.
  - Dropped legacy `role`, `position_type`, `work_type`, and free-text `duration` across SQLAlchemy `Job` model, Pydantic schemas, `StorageRepository`, `rules.py`, `AIEnricher`, `/api/v1/jobs`, OpenAPI client, and React UI (`JobFilters`, `App`, `JobDetailDrawer`, `formatters`, `filterPresets`).

### `OI-003` — Smart filters: Combine 4 months + term & add Rolling internships
- **Area:** Enrichment / Filtering
- **Status:** Done
- **Summary:**
  - Added `term_rolling` (`"Rolling"`) as a core decision in `DecisionEnricher` alongside the 2027 terms.
  - Made `dur_4m` term-aware in `DecisionEnricher` (plus fixed-term seasonal → `4m` inference when no longer duration is detected, without auto-inferring `4m` for `Rolling`-only postings).
  - Made `DecisionEnricher` authoritative for `terms` and `duration_months` in `EnrichmentPipeline` so Stage 1 regex false positives cannot pollute decision results.
  - Updated the frontend filter bar and detail drawer (`Start Term` + `Rolling` chip alongside `Winter 2027`, `Summer 2027`, `Fall 2027`).
