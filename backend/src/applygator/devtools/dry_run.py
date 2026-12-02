"""Live dry-run helper that invokes a fetcher and validates RawJob invariants."""

from __future__ import annotations

import time
from collections.abc import Sequence
from typing import Literal
from urllib.parse import urlparse

from pydantic import BaseModel, Field

from applygator.core.config import CompanyConfig
from applygator.core.schemas import FetchOutcome, RawJob
from applygator.fetchers import get_fetcher
from applygator.fetchers.base import BaseFetcher


class InvariantViolation(BaseModel):
    """Single RawJob schema invariant violation detected during a dry-run."""

    index: int
    code: Literal["empty_title", "invalid_url", "duplicate_key"]
    message: str
    job_key: str | None = None


class DryRunReport(BaseModel):
    """Structured result of a live dry-run including timing and invariant checks."""

    company_id: str
    fetcher_type: str
    outcome: FetchOutcome
    duration_ms: int
    violations: list[InvariantViolation] = Field(default_factory=list)

    @property
    def is_valid(self) -> bool:
        """Return True when fetch succeeded with zero invariant violations."""
        return self.outcome.error is None and not self.violations


def _is_valid_absolute_url(url: str) -> bool:
    if not url or url != url.strip() or any(ch.isspace() for ch in url):
        return False
    parsed = urlparse(url)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def _compute_job_key(job: RawJob) -> str:
    ext_id = (job.external_job_id or "").strip()
    if ext_id:
        return f"ext:{ext_id}"
    return f"url:{job.canonical_url.strip()}"


def validate_raw_jobs(jobs: Sequence[RawJob]) -> list[InvariantViolation]:
    """Validate schema invariants: non-empty title, valid absolute URL, unique job keys."""
    violations: list[InvariantViolation] = []
    seen_keys: dict[str, int] = {}

    for idx, job in enumerate(jobs):
        if not job.title or not job.title.strip():
            violations.append(
                InvariantViolation(
                    index=idx,
                    code="empty_title",
                    message=f"Job at index {idx} has an empty title",
                )
            )

        if not _is_valid_absolute_url(job.canonical_url):
            violations.append(
                InvariantViolation(
                    index=idx,
                    code="invalid_url",
                    message=f"Job at index {idx} has invalid absolute URL: {job.canonical_url!r}",
                )
            )

        key = _compute_job_key(job)
        if key in seen_keys:
            first_idx = seen_keys[key]
            violations.append(
                InvariantViolation(
                    index=idx,
                    code="duplicate_key",
                    job_key=key,
                    message=(
                        f"Job at index {idx} duplicates key {key!r} "
                        f"(first seen at index {first_idx})"
                    ),
                )
            )
        else:
            seen_keys[key] = idx

    return violations


async def execute_dry_run(
    company: CompanyConfig,
    *,
    fetcher: BaseFetcher | None = None,
) -> DryRunReport:
    """Execute a fetcher with timing and validate all returned RawJob invariants."""
    active_fetcher = fetcher if fetcher is not None else get_fetcher(company.fetcher_type)
    started = time.perf_counter()
    outcome = await active_fetcher.fetch(company)
    duration_ms = max(0, round((time.perf_counter() - started) * 1000))

    stats_updates: dict[str, int] = {}
    if outcome.stats.duration_ms == 0:
        stats_updates["duration_ms"] = duration_ms
    if outcome.stats.jobs_found == 0 and outcome.jobs:
        stats_updates["jobs_found"] = len(outcome.jobs)
    if stats_updates:
        outcome = outcome.model_copy(
            update={"stats": outcome.stats.model_copy(update=stats_updates)}
        )

    violations = validate_raw_jobs(outcome.jobs)
    return DryRunReport(
        company_id=company.id,
        fetcher_type=company.fetcher_type,
        outcome=outcome,
        duration_ms=duration_ms,
        violations=violations,
    )


async def run_dry_run(company: CompanyConfig) -> FetchOutcome:
    """Execute the configured fetcher for a single company without persistence."""
    report = await execute_dry_run(company)
    return report.outcome


def format_dry_run_report(report: DryRunReport, *, sample_limit: int = 3) -> str:
    """Format a human-readable CLI report for a DryRunReport."""
    total_jobs = len(report.outcome.jobs)
    pages = report.outcome.stats.pages_fetched
    error_text = report.outcome.error or "none"

    lines = [
        f"Company: {report.company_id} ({report.fetcher_type})",
        (
            f"Jobs found: {total_jobs} | Pages: {pages} "
            f"| Duration: {report.duration_ms} ms | Error: {error_text}"
        ),
    ]

    if report.violations:
        lines.append(f"Invariants: FAIL ({len(report.violations)} violations)")
        for violation in report.violations:
            lines.append(f"  - [{violation.code}] {violation.message}")
    else:
        lines.append("Invariants: PASS (0 violations)")

    samples = report.outcome.jobs[:sample_limit]
    if samples:
        lines.append(f"Sample jobs (showing {len(samples)} of {total_jobs}):")
        for idx, job in enumerate(samples, start=1):
            location = job.location or "N/A"
            id_suffix = f" [id={job.external_job_id}]" if job.external_job_id else ""
            lines.append(
                f"  {idx}. {job.title} ({location}){id_suffix} -> {job.canonical_url}"
            )
    else:
        lines.append("Sample jobs: none")

    return "\n".join(lines)
