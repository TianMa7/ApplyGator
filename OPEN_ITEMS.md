# ApplyGator — Open Items Board

Project tracking board for planned improvements, cleanup tasks, and upcoming features.

## Summary

| ID | Item | Area | Status | Priority |
| :--- | :--- | :--- | :--- | :--- |
| `OI-001` | Docker CI/CD workflow (local/scalable) | Infra / DevOps | Open | Medium |
| `OI-002` | Remove legacy features | Cleanup / Tech Debt | Open | Medium |
| `OI-003` | Smart filters: Combine 4 months + term for better matching | Enrichment / Filtering | Open | Medium |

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
  - Identify legacy backend fields, routes, enrichment fallbacks, and frontend components that are no longer needed after the v1.2.0 multi-facet & hybrid enrichment upgrades.
  - Ensure database migrations, OpenAPI schema, and offline tests stay green after removal.

### `OI-003` — Smart filters: Combine 4 months + term for better matching
- **Area:** Enrichment / Filtering
- **Status:** Open
- **Goal:** Improve job matching by combining 4-month duration signals with academic term signals (e.g., Summer / Fall / Winter) rather than treating them as strictly independent filters.
- **Notes / Scope:**
  - Many standard seasonal internships (e.g., "Summer 2027 Intern") imply a 4-month term without explicitly writing "4 months" in the posting, while co-op postings may specify duration and/or term differently.
  - Combine 4-month duration and term matching in enrichment and/or server-side `/api/v1/jobs` filtering so relevant 4-month seasonal roles aren't missed when filtering by both.

---

## In Progress

_None yet._

---

## Done

_Move completed items here with a link to the commit or release in [`CHANGELOG.md`](CHANGELOG.md)._
