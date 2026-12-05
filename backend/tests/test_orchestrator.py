"""Offline unit tests for targeted syncs and scheduled queue concurrency in SyncOrchestrator."""

from __future__ import annotations

import asyncio
import warnings

import pytest
from applygator.core.config import AppSettings, CompanyConfig
from applygator.core.schemas import FetchOutcome, FetchRunStatus, RawJob
from applygator.enricher import AIEnricher, EnrichmentPipeline
from applygator.fetchers.base import BaseFetcher
from applygator.fetchers.registry import register_fetcher
from applygator.runner.events import EventBus
from applygator.runner.orchestrator import AlreadyRunningError, SyncOrchestrator
from conftest import make_stub_decision_enricher


def _company(
    company_id: str,
    fetcher_type: str,
    *,
    enabled: bool = True,
) -> CompanyConfig:
    return CompanyConfig(
        id=company_id,
        name=company_id.title(),
        careers_url=f"https://{company_id}.example.com/careers",
        fetcher_type=fetcher_type,
        enabled=enabled,
    )


async def test_targeted_sync_only_fetches_requested_enabled_companies(
    repo_and_engine,
) -> None:
    repo, _ = repo_and_engine
    fetched: list[str] = []

    @register_fetcher("test_orch_targeted")
    class _TargetedFetcher(BaseFetcher):
        async def fetch(self, company: CompanyConfig) -> FetchOutcome:
            fetched.append(company.id)
            return FetchOutcome(
                jobs=[
                    RawJob(
                        external_job_id=f"{company.id}-1",
                        canonical_url=f"https://{company.id}.example.com/jobs/1",
                        title="Software Engineer",
                        raw_description="Full-time remote role",
                        location="Remote",
                    )
                ]
            )

    companies = [
        _company("alpha", "test_orch_targeted", enabled=True),
        _company("beta", "test_orch_targeted", enabled=True),
        _company("gamma", "test_orch_targeted", enabled=False),
    ]
    await repo.upsert_companies(companies)

    bus = EventBus(max_queue_size=50, heartbeat_interval=5.0)
    events: list[dict[str, object]] = []

    async def _collect() -> None:
        async for evt in bus.subscribe():
            events.append(evt)
            if evt.get("type") == "run_finished":
                break

    collector = asyncio.create_task(_collect())
    await asyncio.sleep(0)

    pipeline = EnrichmentPipeline(
        repository=repo,
        ai_enricher=AIEnricher(api_key=None),
        decision_enricher=make_stub_decision_enricher(),
    )
    orchestrator = SyncOrchestrator(
        repository=repo,
        enrichment=pipeline,
        settings=AppSettings(),
        event_bus=bus,
    )

    runs = await orchestrator.run_once(companies, company_ids=["beta", "gamma"])
    await asyncio.wait_for(collector, timeout=2.0)

    assert fetched == ["beta"]
    assert [r.company_id for r in runs] == ["beta"]
    assert runs[0].status == FetchRunStatus.SUCCESS
    assert events[0] == {"type": "run_started", "companies": ["beta"]}


async def test_overlapping_scheduled_ticks_queue_deduplicate_and_block_manual_409(
    repo_and_engine,
) -> None:
    repo, _ = repo_and_engine
    alpha_started = asyncio.Event()
    alpha_release = asyncio.Event()
    execution_order: list[str] = []
    active_count = 0
    max_concurrent = 0

    @register_fetcher("test_orch_sched_queue")
    class _SequencedFetcher(BaseFetcher):
        async def fetch(self, company: CompanyConfig) -> FetchOutcome:
            nonlocal active_count, max_concurrent
            active_count += 1
            max_concurrent = max(max_concurrent, active_count)
            try:
                execution_order.append(company.id)
                if company.id == "alpha":
                    alpha_started.set()
                    await alpha_release.wait()
                return FetchOutcome(jobs=[])
            finally:
                active_count -= 1

    companies = [
        _company("alpha", "test_orch_sched_queue"),
        _company("beta", "test_orch_sched_queue"),
        _company("gamma", "test_orch_sched_queue"),
    ]
    await repo.upsert_companies(companies)

    pipeline = EnrichmentPipeline(
        repository=repo,
        ai_enricher=AIEnricher(api_key=None),
        decision_enricher=make_stub_decision_enricher(),
    )
    orchestrator = SyncOrchestrator(
        repository=repo,
        enrichment=pipeline,
        settings=AppSettings(),
        companies_provider=lambda: companies,
    )

    # First scheduled tick starts running alpha
    assert orchestrator.enqueue_scheduled_sync("alpha") is True
    await asyncio.wait_for(alpha_started.wait(), timeout=2.0)
    assert orchestrator.is_running is True

    # Manual triggers during an active scheduled sync must immediately fail (409 Conflict)
    with pytest.raises(AlreadyRunningError):
        await orchestrator.run_once(companies)
    with pytest.raises(AlreadyRunningError):
        orchestrator.start_background(companies)

    # Overlapping scheduled ticks queue without dropping and deduplicate repeated IDs
    assert orchestrator.enqueue_scheduled_sync("beta") is True
    assert orchestrator.enqueue_scheduled_sync("gamma") is True
    assert orchestrator.enqueue_scheduled_sync("beta") is False
    assert orchestrator.pending_scheduled_ids == ("beta", "gamma")

    # Release alpha and wait for the drain task to finish beta and gamma sequentially
    alpha_release.set()
    drain_task = orchestrator.drain_task
    assert drain_task is not None
    await asyncio.wait_for(drain_task, timeout=2.0)

    assert execution_order == ["alpha", "beta", "gamma"]
    assert max_concurrent == 1
    assert orchestrator.is_running is False
    assert orchestrator.pending_scheduled_ids == ()
    assert orchestrator.drain_task is None


async def test_scheduled_ticks_during_manual_run_drain_after_manual_finishes(
    repo_and_engine,
) -> None:
    repo, _ = repo_and_engine
    manual_started = asyncio.Event()
    manual_release = asyncio.Event()
    fetched: list[str] = []
    beta_done = asyncio.Event()

    @register_fetcher("test_orch_manual_then_sched")
    class _ManualThenSchedFetcher(BaseFetcher):
        async def fetch(self, company: CompanyConfig) -> FetchOutcome:
            fetched.append(company.id)
            if company.id == "alpha":
                manual_started.set()
                await manual_release.wait()
            elif company.id == "beta":
                beta_done.set()
            return FetchOutcome(jobs=[])

    companies = [
        _company("alpha", "test_orch_manual_then_sched"),
        _company("beta", "test_orch_manual_then_sched"),
    ]
    await repo.upsert_companies(companies)

    pipeline = EnrichmentPipeline(
        repository=repo,
        ai_enricher=AIEnricher(api_key=None),
        decision_enricher=make_stub_decision_enricher(),
    )
    orchestrator = SyncOrchestrator(
        repository=repo,
        enrichment=pipeline,
        settings=AppSettings(),
        companies_provider=lambda: companies,
    )

    bg_task = orchestrator.start_background(companies, company_ids=["alpha"])
    await asyncio.wait_for(manual_started.wait(), timeout=2.0)

    # Scheduled tick arrives while manual sync holds the lock
    assert orchestrator.enqueue_scheduled_sync("beta") is True
    assert orchestrator.pending_scheduled_ids == ("beta",)

    manual_release.set()
    await asyncio.wait_for(bg_task, timeout=2.0)
    await asyncio.wait_for(beta_done.wait(), timeout=2.0)
    if orchestrator.drain_task is not None:
        await asyncio.wait_for(orchestrator.drain_task, timeout=2.0)

    assert fetched == ["alpha", "beta"]
    assert orchestrator.is_running is False
    assert orchestrator.pending_scheduled_ids == ()


async def test_shutdown_clears_pending_scheduled_queue_without_unawaited_coroutines(
    repo_and_engine,
) -> None:
    repo, _ = repo_and_engine
    started = asyncio.Event()
    never_release = asyncio.Event()

    @register_fetcher("test_orch_shutdown_sched")
    class _HangingFetcher(BaseFetcher):
        async def fetch(self, company: CompanyConfig) -> FetchOutcome:
            started.set()
            await never_release.wait()
            return FetchOutcome(jobs=[])

    companies = [
        _company("alpha", "test_orch_shutdown_sched"),
        _company("beta", "test_orch_shutdown_sched"),
        _company("gamma", "test_orch_shutdown_sched"),
    ]
    await repo.upsert_companies(companies)

    pipeline = EnrichmentPipeline(
        repository=repo,
        ai_enricher=AIEnricher(api_key=None),
        decision_enricher=make_stub_decision_enricher(),
    )
    orchestrator = SyncOrchestrator(
        repository=repo,
        enrichment=pipeline,
        settings=AppSettings(),
        companies_provider=lambda: companies,
    )

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", RuntimeWarning)

        assert orchestrator.enqueue_scheduled_sync("alpha") is True
        await asyncio.wait_for(started.wait(), timeout=2.0)
        assert orchestrator.enqueue_scheduled_sync("beta") is True
        assert orchestrator.enqueue_scheduled_sync("gamma") is True
        assert orchestrator.pending_scheduled_ids == ("beta", "gamma")

        await orchestrator.shutdown()

    unawaited = [w for w in caught if "was never awaited" in str(w.message)]
    assert unawaited == []
    assert orchestrator.is_running is False
    assert orchestrator.pending_scheduled_ids == ()
    assert orchestrator.drain_task is None
    assert orchestrator.background_task is None
