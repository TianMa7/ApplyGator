"""APScheduler 3.x AsyncIOScheduler configuration with per-company intervals."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime, timedelta

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger

from applygator.core.config import CompanyConfig
from applygator.runner.orchestrator import SyncOrchestrator

POLL_JOB_ID_PREFIX = "poll:"
DEFAULT_JITTER_SECONDS = 30
DEFAULT_STAGGER_SECONDS = 15
DEFAULT_MISFIRE_GRACE_TIME = 300


def _ensure_utc(dt: datetime) -> datetime:
    """Normalize a naive (assumed UTC) or timezone-aware datetime to UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def compute_next_run_time(
    *,
    last_started_at: datetime | None,
    interval_hours: int,
    now: datetime,
    stagger_index: int,
    stagger_seconds: int = DEFAULT_STAGGER_SECONDS,
) -> tuple[datetime, bool]:
    """Compute restart-aware next_run_time for a company.

    Returns ``(next_run_time, used_stagger)`` where ``used_stagger`` is True
    when the company was overdue or had never run and consumed a stagger slot.
    """
    reference_now = _ensure_utc(now)
    if last_started_at is not None:
        due_at = _ensure_utc(last_started_at) + timedelta(hours=interval_hours)
        if due_at > reference_now:
            return due_at, False
    return reference_now + timedelta(seconds=stagger_seconds * stagger_index), True


def create_scheduler(
    orchestrator: SyncOrchestrator,
    companies_provider: Callable[[], list[CompanyConfig]],
    interval_hours: int = 6,
    *,
    last_run_times: Mapping[str, datetime | None] | None = None,
    now: datetime | None = None,
    jitter_seconds: int = DEFAULT_JITTER_SECONDS,
    stagger_seconds: int = DEFAULT_STAGGER_SECONDS,
    misfire_grace_time: int = DEFAULT_MISFIRE_GRACE_TIME,
) -> AsyncIOScheduler:
    """Create a configured APScheduler 3.x AsyncIOScheduler with per-company poll jobs.

    Registers one ``IntervalTrigger`` job per enabled company (``id=f"poll:{company.id}"``)
    using ``company.poll_interval_hours`` with fallback to ``interval_hours``.
    Disabled companies are skipped.

    When ``last_run_times`` is supplied, ``next_run_time`` is seeded in a restart-aware
    manner: companies whose ``last_started_at + interval`` is in the future keep that due
    time, while overdue or never-run companies are staggered by ``stagger_seconds * index``
    (1-based) to prevent startup thundering-herd spikes.
    """
    scheduler = AsyncIOScheduler(timezone=UTC)
    reference_now = _ensure_utc(now or datetime.now(UTC))
    companies = companies_provider()

    stagger_index = 1
    for company in companies:
        if not company.enabled:
            continue

        effective_hours = (
            company.poll_interval_hours
            if company.poll_interval_hours and company.poll_interval_hours > 0
            else interval_hours
        )
        last_started = last_run_times.get(company.id) if last_run_times else None
        next_run_time, used_stagger = compute_next_run_time(
            last_started_at=last_started,
            interval_hours=effective_hours,
            now=reference_now,
            stagger_index=stagger_index,
            stagger_seconds=stagger_seconds,
        )
        if used_stagger:
            stagger_index += 1

        def _make_company_job(cid: str) -> Callable[[], Awaitable[None]]:
            async def _scheduled_company_job() -> None:
                orchestrator.enqueue_scheduled_sync(
                    cid,
                    companies_provider=companies_provider,
                )

            return _scheduled_company_job

        scheduler.add_job(
            _make_company_job(company.id),
            trigger=IntervalTrigger(
                hours=effective_hours,
                jitter=jitter_seconds,
                timezone=UTC,
            ),
            id=f"{POLL_JOB_ID_PREFIX}{company.id}",
            next_run_time=next_run_time,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=misfire_grace_time,
            replace_existing=True,
        )

    return scheduler


async def create_scheduler_async(
    orchestrator: SyncOrchestrator,
    companies_provider: Callable[[], list[CompanyConfig]],
    interval_hours: int = 6,
    *,
    last_run_times: Mapping[str, datetime | None]
    | Callable[[], Awaitable[Mapping[str, datetime | None]]]
    | None = None,
    now: datetime | None = None,
    jitter_seconds: int = DEFAULT_JITTER_SECONDS,
    stagger_seconds: int = DEFAULT_STAGGER_SECONDS,
    misfire_grace_time: int = DEFAULT_MISFIRE_GRACE_TIME,
) -> AsyncIOScheduler:
    """Async variant of ``create_scheduler`` supporting an async ``last_run_times`` lookup."""
    resolved_last_runs: Mapping[str, datetime | None] | None
    if callable(last_run_times):
        resolved_last_runs = await last_run_times()
    else:
        resolved_last_runs = last_run_times

    return create_scheduler(
        orchestrator=orchestrator,
        companies_provider=companies_provider,
        interval_hours=interval_hours,
        last_run_times=resolved_last_runs,
        now=now,
        jitter_seconds=jitter_seconds,
        stagger_seconds=stagger_seconds,
        misfire_grace_time=misfire_grace_time,
    )


def get_next_run_times(scheduler: AsyncIOScheduler) -> dict[str, datetime | None]:
    """Return ``{company_id: next_run_time}`` for all registered per-company poll jobs."""
    next_runs: dict[str, datetime | None] = {}
    for job in scheduler.get_jobs():
        if not job.id.startswith(POLL_JOB_ID_PREFIX):
            continue
        company_id = job.id[len(POLL_JOB_ID_PREFIX) :]
        next_run: datetime | None = job.next_run_time
        next_runs[company_id] = _ensure_utc(next_run) if next_run is not None else None
    return next_runs
