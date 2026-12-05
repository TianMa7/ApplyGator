# ApplyGator — Open Items Board

Project tracking board for planned improvements, cleanup tasks, and upcoming features.

## Summary

| ID | Item | Area | Status | Priority |
| :--- | :--- | :--- | :--- | :--- |
| `OI-001` | Docker CI/CD workflow (local/scalable) | Infra / DevOps | Done | Medium |
| `OI-002` | Remove legacy features (including deprecating `role`) | Cleanup / Tech Debt | Done | Medium |
| `OI-003` | Smart filters: Combine 4 months + term & add Rolling internships | Enrichment / Filtering | Done | Medium |
| `OI-004` | Stage 1 pre-gate before `DecisionEnricher` (skip obvious non-internships) | Enrichment / Cost | Done | Medium |
| `OI-005` | Core decisions & filters: Country (`CA`/`US`/`Other`) and US Citizen required | Enrichment / API / UI | Done | Medium |
| `OI-006` | Config & CLI toggle for Stage 1 pre-gate (`decision_pregate_enabled`) | Enrichment / Config | Open | Low |

---

## Open

### `OI-006` — Config & CLI toggle for Stage 1 pre-gate (`decision_pregate_enabled`)
- **Area:** Enrichment / Config
- **Status:** Open
- **Goal:** Allow enabling/disabling the Stage 1 pre-gate via runtime configuration and CLI without code changes (useful for recall audits or forcing full `DecisionEnricher` runs).
- **Notes / Scope:**
  - Add `decision_pregate_enabled: bool = True` to `AppSettings` (`APPLYGATOR_DECISION_PREGATE_ENABLED` / `config/settings.yaml`).
  - Pass `enable_pregate` into `EnrichmentPipeline` from FastAPI app startup and `cli.py`, and add a `--no-pregate` flag to `applygator dev re-enrich`.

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

### `OI-004` — Stage 1 pre-gate before `DecisionEnricher`
- **Area:** Enrichment / Cost
- **Status:** Done
- **Summary:**
  - Added high-recall `should_skip_decision_pregate()` in `enricher/rules.py` that fast-skips Stage 2A only when ATS `employment_type` is not an internship, `title`/`department`/`team` contain zero student/intern/co-op/campus/seasonal signals, and `title` clearly indicates a senior, leadership, or executive role.
  - Wired the pre-gate into `EnrichmentPipeline.run()`, persisting `is_internship=False`, `internship_probability=0.0`, `decision_model_version="stage1-pregate"`, and preserved Stage 1 ATS/pay metadata without consuming `DecisionEnricher` quota or triggering Stage 2B.
  - Added offline unit and pipeline tests covering senior fast-skips, student/campus/ATS-intern guardrails, and ambiguous-title routing.

### `OI-005` — Core decisions & filters: Country (`CA`/`US`/`Other`) and US Citizen required
- **Area:** Enrichment / API / UI
- **Status:** Done
- **Summary:**
  - Added decision-model-only `country` (`choice`: `CA` / `US` / `Other`, confidence `>= 0.60`) and `us_citizen_required` (`noul`, threshold `>= 0.50`, covering US citizenship, ITAR/EAR US person, and security clearance requirements) to `APPLYGATOR_QUESTIONS` in `DecisionEnricher` (20 questions total, zero regex fallback).
  - Added `country` and `us_citizen_required` SQLite columns + indexes via idempotent startup migration, exposed them on `JobSummary`/`JobDetail`, and added server-side SQL filtering (`countries`, `us_citizen_required`, and `exclude_us_citizen_required` preserving `False`/`NULL`) on `/api/v1/jobs`.
  - Regenerated the OpenAPI TypeScript client and added Country filter chips (`CA`, `US`, `Other`), an `Exclude US Citizen / ITAR` filter chip, saved preset support, and job card + detail drawer badges in the React UI.
