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


async def test_orchestrator_emits_run_finished_with_error_when_enrichment_fails(
    repo_and_engine,
) -> None:
    repo, _ = repo_and_engine

    @register_fetcher("test_orch_enrich_fail")
    class _SingleJobFetcher(BaseFetcher):
        async def fetch(self, company: CompanyConfig) -> FetchOutcome:
            return FetchOutcome(
                jobs=[
                    RawJob(
                        external_job_id=f"{company.id}-1",
                        canonical_url=f"https://{company.id}.example.com/jobs/1",
                        title="Robotics Intern",
                        raw_description="Build autonomy stacks.",
                        location="Toronto, ON",
                    )
                ]
            )

    companies = [_company("alpha", "test_orch_enrich_fail")]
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

    class _FailingPipeline:
        async def run(self) -> int:
            raise RuntimeError("503 Gemini Decision API unavailable")

    orchestrator = SyncOrchestrator(
        repository=repo,
        enrichment=_FailingPipeline(),  # type: ignore[arg-type]
        settings=AppSettings(),
        event_bus=bus,
    )

    with pytest.raises(RuntimeError, match="503 Gemini Decision API unavailable"):
        await orchestrator.run_once(companies)

    await asyncio.wait_for(collector, timeout=2.0)

    finished_events = [e for e in events if e.get("type") == "run_finished"]
    assert len(finished_events) == 1
    assert finished_events[0]["runs"] == 1
    assert "503 Gemini Decision API unavailable" in str(finished_events[0]["error"])
    assert orchestrator.is_running is False


async def test_orchestrator_continues_past_per_company_storage_error(
    repo_and_engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, _ = repo_and_engine

    @register_fetcher("test_orch_storage_err")
    class _OkFetcher(BaseFetcher):
        async def fetch(self, company: CompanyConfig) -> FetchOutcome:
            return FetchOutcome(
                jobs=[
                    RawJob(
                        external_job_id=f"{company.id}-1",
                        canonical_url=f"https://{company.id}.example.com/jobs/1",
                        title="Software Engineer",
                        raw_description="Full-time role.",
                        location="Remote",
                    )
                ]
            )

    companies = [
        _company("alpha", "test_orch_storage_err"),
        _company("beta", "test_orch_storage_err"),
    ]
    await repo.upsert_companies(companies)

    original_sync = repo.sync_fetch_outcome

    async def _flaky_sync(company_id: str, *args, **kwargs):
        if company_id == "alpha":
            raise RuntimeError("sqlite database is locked")
        return await original_sync(company_id, *args, **kwargs)

    monkeypatch.setattr(repo, "sync_fetch_outcome", _flaky_sync)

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

    runs = await orchestrator.run_once(companies)
    await asyncio.wait_for(collector, timeout=2.0)

    assert [r.company_id for r in runs] == ["beta"]
    assert runs[0].status == FetchRunStatus.SUCCESS

    company_finished = [e for e in events if e.get("type") == "company_finished"]
    assert len(company_finished) == 2
    assert company_finished[0]["company_id"] == "alpha"
    assert company_finished[0]["status"] == "failed"
    assert "sqlite database is locked" in str(company_finished[0].get("error", ""))
    assert company_finished[1]["company_id"] == "beta"
    assert company_finished[1]["status"] == "success"

    run_finished = [e for e in events if e.get("type") == "run_finished"]
    assert len(run_finished) == 1
    assert run_finished[0] == {"type": "run_finished", "runs": 1}

