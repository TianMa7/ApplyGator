"""Offline unit tests for per-company restart-aware APScheduler configuration."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

from applygator.core.config import AppSettings, CompanyConfig
from applygator.core.schemas import FetchOutcome
from applygator.enricher import AIEnricher, EnrichmentPipeline
from applygator.fetchers.base import BaseFetcher
from applygator.fetchers.registry import register_fetcher
from applygator.runner.orchestrator import SyncOrchestrator
from applygator.runner.scheduler import (
    create_scheduler,
    create_scheduler_async,
    get_next_run_times,
)
from apscheduler.triggers.interval import IntervalTrigger
from conftest import make_stub_decision_enricher


def _make_company(
    company_id: str,
    *,
    enabled: bool = True,
    poll_interval_hours: int = 6,
    fetcher_type: str = "greenhouse",
) -> CompanyConfig:
    return CompanyConfig(
        id=company_id,
        name=company_id.title(),
        careers_url=f"https://{company_id}.example.com/careers",
        fetcher_type=fetcher_type,
        enabled=enabled,
        poll_interval_hours=poll_interval_hours,
    )


def _make_orchestrator(repo) -> SyncOrchestrator:
    pipeline = EnrichmentPipeline(
        repository=repo,
        ai_enricher=AIEnricher(api_key=None),
        decision_enricher=make_stub_decision_enricher(),
    )
    return SyncOrchestrator(
        repository=repo,
        enrichment=pipeline,
        settings=AppSettings(),
    )


async def test_per_company_job_registration_intervals_fallback_and_disabled(
    repo_and_engine,
) -> None:
    repo, _ = repo_and_engine
    orchestrator = _make_orchestrator(repo)

    companies = [
        _make_company("fast_co", enabled=True, poll_interval_hours=2),
        _make_company("slow_co", enabled=True, poll_interval_hours=12),
        # Explicit 0 triggers fallback to default interval_hours
        _make_company("fallback_co", enabled=True, poll_interval_hours=0),
        _make_company("disabled_co", enabled=False, poll_interval_hours=1),
    ]

    scheduler = create_scheduler(
        orchestrator=orchestrator,
        companies_provider=lambda: companies,
        interval_hours=8,
    )

    jobs = {job.id: job for job in scheduler.get_jobs()}
    assert set(jobs.keys()) == {"poll:fast_co", "poll:slow_co", "poll:fallback_co"}
    assert "poll:disabled_co" not in jobs

    for job_id, expected_hours in (
        ("poll:fast_co", 2),
        ("poll:slow_co", 12),
        ("poll:fallback_co", 8),
    ):
        job = jobs[job_id]
        assert isinstance(job.trigger, IntervalTrigger)
        assert job.trigger.interval == timedelta(hours=expected_hours)
        assert job.trigger.jitter == 30
        assert job.coalesce is True
        assert job.max_instances == 1
        assert job.misfire_grace_time == 300


async def test_restart_aware_next_run_time_seeding_future_overdue_and_never_run(
    repo_and_engine,
) -> None:
    repo, _ = repo_and_engine
    orchestrator = _make_orchestrator(repo)
    now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)

    companies = [
        _make_company("future_aware", poll_interval_hours=6),
        _make_company("future_naive", poll_interval_hours=4),
        _make_company("overdue_co", poll_interval_hours=2),
        _make_company("never_run_co", poll_interval_hours=6),
        _make_company("disabled_co", enabled=False, poll_interval_hours=1),
    ]
    last_run_times: dict[str, datetime | None] = {
        # Ran 1 hour ago with 6h interval -> due in 5h
        "future_aware": now - timedelta(hours=1),
        # Naive UTC timestamp from SQLite: ran 2 hours ago with 4h interval -> due in 2h
        "future_naive": (now - timedelta(hours=2)).replace(tzinfo=None),
        # Ran 3 hours ago with 2h interval -> overdue -> stagger slot 1 (+15s)
        "overdue_co": now - timedelta(hours=3),
        # Never run -> stagger slot 2 (+30s)
        "never_run_co": None,
    }

    scheduler = create_scheduler(
        orchestrator=orchestrator,
        companies_provider=lambda: companies,
        interval_hours=6,
        last_run_times=last_run_times,
        now=now,
        stagger_seconds=15,
    )

    next_runs = get_next_run_times(scheduler)
    assert next_runs == {
        "future_aware": now + timedelta(hours=5),
        "future_naive": now + timedelta(hours=2),
        "overdue_co": now + timedelta(seconds=15),
        "never_run_co": now + timedelta(seconds=30),
    }


async def test_create_scheduler_async_and_get_next_run_times_while_running(
    repo_and_engine,
) -> None:
    repo, _ = repo_and_engine
    orchestrator = _make_orchestrator(repo)
    now = datetime.now(UTC)

    companies = [
        _make_company("alpha", poll_interval_hours=6),
        _make_company("beta", poll_interval_hours=3),
    ]

    async def _lookup_last_runs() -> dict[str, datetime | None]:
        return {
            "alpha": now - timedelta(hours=1),
            "beta": now - timedelta(hours=10),
        }

    scheduler = await create_scheduler_async(
        orchestrator=orchestrator,
        companies_provider=lambda: companies,
        interval_hours=6,
        last_run_times=_lookup_last_runs,
        now=now,
    )

    # Add an unrelated job to confirm get_next_run_times only returns poll: jobs
    async def _noop() -> None:
        return None

    scheduler.add_job(_noop, trigger="interval", hours=24, id="maintenance:cleanup")
    scheduler.start()
    try:
        next_runs = get_next_run_times(scheduler)
        assert set(next_runs.keys()) == {"alpha", "beta"}
        assert next_runs["alpha"] == now + timedelta(hours=5)
        assert next_runs["beta"] == now + timedelta(seconds=15)
    finally:
        scheduler.shutdown(wait=False)


async def test_scheduled_job_callback_enqueues_only_its_company(
    repo_and_engine,
) -> None:
    repo, _ = repo_and_engine
    fetched_ids: list[str] = []
    done = asyncio.Event()

    @register_fetcher("test_sched_callback")
    class _RecordingFetcher(BaseFetcher):
        async def fetch(self, company: CompanyConfig) -> FetchOutcome:
            fetched_ids.append(company.id)
            done.set()
            return FetchOutcome(jobs=[])

    companies = [
        _make_company("alpha", fetcher_type="test_sched_callback"),
        _make_company("beta", fetcher_type="test_sched_callback"),
    ]
    await repo.upsert_companies(companies)
    orchestrator = _make_orchestrator(repo)

    scheduler = create_scheduler(
        orchestrator=orchestrator,
        companies_provider=lambda: companies,
        interval_hours=6,
    )

    job = scheduler.get_job("poll:beta")
    assert job is not None
    await job.func()
    await asyncio.wait_for(done.wait(), timeout=2.0)
    if orchestrator.drain_task is not None:
        await asyncio.wait_for(orchestrator.drain_task, timeout=2.0)

    assert fetched_ids == ["beta"]
    await orchestrator.shutdown()
