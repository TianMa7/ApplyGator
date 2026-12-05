# ApplyGator — Open Items Board

Project tracking board for planned improvements, cleanup tasks, and upcoming features.

## Summary

| ID | Item | Area | Status | Priority |
| :--- | :--- | :--- | :--- | :--- |
| `OI-001` | Docker CI/CD workflow (local/scalable) | Infra / DevOps | Open | Medium |
| `OI-002` | Remove legacy features (including deprecating `role`) | Cleanup / Tech Debt | Open | Medium |
| `OI-003` | Smart filters: Combine 4 months + term & add Rolling internships | Enrichment / Filtering | Done | Medium |
| `OI-004` | Stage 1 pre-gate before `DecisionEnricher` (skip obvious non-internships) | Enrichment / Cost | Open | Medium |

---

## Open

### `OI-001` — Docker CI/CD workflow (local/scalable)
- **Area:** Infra / DevOps
- **Status:** Open
- **Goal:** Establish a repeatable Docker build, test, and deployment workflow that works cleanly for local self-hosting and scales cleanly to CI/CD pipelines (e.g., automated image builds, tagging, caching, and registry publishing for `:slim` and `:full` targets).
- **Notes / Scope:**
  - Local workflow: fast, reproducible builds and updates via `docker/Dockerfile` and `docker/docker-compose.yml`.
  - Scalable CI/CD: automated lint/typecheck/test gates, multi-target (`slim` / `full`) image builds with layer caching, and versioned image publishing.

### `OI-002` — Remove legacy features
- **Area:** Cleanup / Tech Debt
- **Status:** Open
- **Goal:** Audit and remove deprecated or superseded legacy code paths, filters, config options, and UI elements left over from earlier versions.
- **Notes / Scope:**
  - **Fail-fast `DecisionEnricher` & remove fallback code:** Require `DecisionEnricher` / `google-genai` directly rather than silently degrading to Stage 1 regex or legacy `AIEnricher` fallback; raise a direct error if `DecisionEnricher` or `google-genai` cannot run, and remove all fallback code paths designed for keyless/degraded operation.
  - **Fully deprecate `role`** (superseded by `disciplines` from `DecisionEnricher`) across enrichment, API filters/responses, and frontend cards/drawer/filters.
  - Identify other legacy backend fields (`duration` string, `work_type`, `position_type`), routes, and frontend components that are no longer needed after the v1.2.0 multi-facet & hybrid enrichment upgrades.
  - Ensure database migrations, OpenAPI schema, and offline tests stay green after removal.

### `OI-004` — Stage 1 pre-gate before `DecisionEnricher`
- **Area:** Enrichment / Cost
- **Status:** Open
- **Goal:** Avoid sending obvious global non-internship roles at multinational companies (e.g., Senior/Staff/Director/Manager postings with zero intern/co-op/student/campus signals) to `DecisionEnricher`, reducing API usage and `decision_rpm` pressure while preserving high recall for internships.
- **Notes / Scope:**
  - Add a high-recall Stage 1 pre-gate that only fast-skips Stage 2A when title + department contain zero student/intern/co-op/campus signals and clearly indicate a senior/permanent role (and ATS `employment_type` is not `intern`).
  - Route all ambiguous, student, co-op, or ATS-intern postings to `DecisionEnricher` as usual.

---

## In Progress

_None yet._

---

## Done

### `OI-003` — Smart filters: Combine 4 months + term & add Rolling internships
- **Area:** Enrichment / Filtering
- **Status:** Done
- **Summary:**
  - Added `term_rolling` (`"Rolling"`) as a core decision in `DecisionEnricher` alongside the 2027 terms.
  - Made `dur_4m` term-aware in `DecisionEnricher` (plus fixed-term seasonal → `4m` inference when no longer duration is detected, without auto-inferring `4m` for `Rolling`-only postings).
  - Made `DecisionEnricher` authoritative for `terms` and `duration_months` in `EnrichmentPipeline` so Stage 1 regex false positives cannot pollute decision results.
  - Updated the frontend filter bar and detail drawer (`Start Term` + `Rolling` chip alongside `Winter 2027`, `Summer 2027`, `Fall 2027`).
