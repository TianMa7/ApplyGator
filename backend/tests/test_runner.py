"""Offline unit tests for SyncOrchestrator and EventBus runner hardening."""

from __future__ import annotations

import asyncio

import pytest
from applygator.core.config import AppSettings, CompanyConfig
from applygator.core.schemas import (
    EnrichmentStatus,
    FetchOutcome,
    FetchRunStatus,
    JobFilterParams,
    RawJob,
)
from applygator.enricher import AIEnricher, EnrichmentPipeline
from applygator.fetchers.base import BaseFetcher
from applygator.fetchers.registry import register_fetcher
from applygator.runner import AlreadyRunningError, EventBus, SyncOrchestrator
from conftest import make_stub_decision_enricher


async def test_orchestrator_per_company_fault_isolation_and_events(
    repo_and_engine,
) -> None:
    repo, _ = repo_and_engine

    companies = [
        CompanyConfig(
            id="failing_co",
            name="Failing Co",
            careers_url="https://failing.example.com/careers",
            fetcher_type="test_runner_fail",
            enabled=True,
        ),
        CompanyConfig(
            id="healthy_co",
            name="Healthy Co",
            careers_url="https://healthy.example.com/careers",
            fetcher_type="test_runner_ok",
            enabled=True,
        ),
        CompanyConfig(
            id="disabled_co",
            name="Disabled Co",
            careers_url="https://disabled.example.com/careers",
            fetcher_type="test_runner_fail",
            enabled=False,
        ),
    ]
    await repo.upsert_companies(companies)

    @register_fetcher("test_runner_fail")
    class _FailingFetcher(BaseFetcher):
        async def fetch(self, company: CompanyConfig) -> FetchOutcome:
            raise RuntimeError("upstream timeout")

    @register_fetcher("test_runner_ok")
    class _HealthyFetcher(BaseFetcher):
        async def fetch(self, company: CompanyConfig) -> FetchOutcome:
            return FetchOutcome(
                jobs=[
                    RawJob(
                        external_job_id="ok-1",
                        canonical_url="https://healthy.example.com/jobs/ok-1",
                        title="Backend Engineer",
                        raw_description="Full-time remote backend role.",
                        location="Remote",
                    )
                ]
            )

    bus = EventBus(max_queue_size=50, heartbeat_interval=5.0)
    received: list[dict[str, object]] = []

    async def _collect_events() -> None:
        async for evt in bus.subscribe():
            received.append(evt)
            if evt.get("type") == "run_finished":
                break

    collector = asyncio.create_task(_collect_events())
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

    assert len(runs) == 2
    by_company = {r.company_id: r for r in runs}
    assert by_company["failing_co"].status == FetchRunStatus.FAILED
    assert by_company["failing_co"].error_message == "upstream timeout"
    assert by_company["healthy_co"].status == FetchRunStatus.SUCCESS
    assert by_company["healthy_co"].jobs_found == 1
    assert by_company["healthy_co"].new_jobs == 1

    # Healthy company's job was persisted and enriched
    listed = await repo.list_jobs(JobFilterParams(company_id="healthy_co"))
    assert listed.total == 1
    assert listed.items[0].enrichment_status == EnrichmentStatus.DONE

    # Expected event lifecycle was published
    event_types = [e["type"] for e in received]
    assert event_types == [
        "run_started",
        "company_started",
        "company_finished",
        "company_started",
        "company_finished",
        "enrichment_finished",
        "run_finished",
    ]


async def test_orchestrator_single_flight_and_clean_shutdown(
    repo_and_engine,
) -> None:
    repo, _ = repo_and_engine
    gate = asyncio.Event()
    started = asyncio.Event()

    company = CompanyConfig(
        id="gated_co",
        name="Gated Co",
        careers_url="https://gated.example.com/careers",
        fetcher_type="test_runner_gated",
        enabled=True,
    )
    await repo.upsert_companies([company])

    @register_fetcher("test_runner_gated")
    class _GatedFetcher(BaseFetcher):
        async def fetch(self, company: CompanyConfig) -> FetchOutcome:
            started.set()
            await gate.wait()
            return FetchOutcome(jobs=[])

    pipeline = EnrichmentPipeline(
        repository=repo,
        ai_enricher=AIEnricher(api_key=None),
        decision_enricher=make_stub_decision_enricher(),
    )
    orchestrator = SyncOrchestrator(
        repository=repo,
        enrichment=pipeline,
        settings=AppSettings(),
    )

    # Shutdown while idle is a safe no-op
    await orchestrator.shutdown()
    assert not orchestrator.is_running
    assert orchestrator.background_task is None

    task = orchestrator.start_background([company])
    assert orchestrator.is_running
    assert orchestrator.background_task is task

    await asyncio.wait_for(started.wait(), timeout=2.0)

    # Single-flight guard rejects concurrent runs
    with pytest.raises(AlreadyRunningError):
        await orchestrator.run_once([company])
    with pytest.raises(AlreadyRunningError):
        orchestrator.start_background([company])

    # Shutdown cancels and awaits the tracked background task cleanly
    await orchestrator.shutdown()
    assert task.cancelled()
    assert not orchestrator.is_running
    assert orchestrator.background_task is None

    # After shutdown, a new run can acquire the guard and finish normally
    gate.set()
    runs = await orchestrator.run_once([company])
    assert len(runs) == 1
    assert runs[0].status == FetchRunStatus.SUCCESS
    assert not orchestrator.is_running


async def test_event_bus_bounded_queue_evicts_oldest_on_slow_client() -> None:
    bus = EventBus(max_queue_size=2, heartbeat_interval=5.0)
    stream = bus.subscribe()

    # Start subscriber so its queue is registered on the bus
    first_read = asyncio.create_task(anext(stream))
    await asyncio.sleep(0)
    assert bus.subscriber_count == 1

    # Deliver one event to satisfy the initial read, then stop reading (slow client)
    await bus.publish({"seq": 0})
    assert await first_read == {"seq": 0}

    # Publish 5 events without the subscriber draining: must not block and keeps newest 2
    for seq in range(1, 6):
        await bus.publish({"seq": seq})

    ev1 = await asyncio.wait_for(anext(stream), timeout=1.0)
    ev2 = await asyncio.wait_for(anext(stream), timeout=1.0)
    assert [ev1, ev2] == [{"seq": 4}, {"seq": 5}]

    await stream.aclose()
    assert bus.subscriber_count == 0


async def test_event_bus_emits_periodic_heartbeat_when_idle() -> None:
    bus = EventBus(max_queue_size=10, heartbeat_interval=0.05)
    stream = bus.subscribe()

    try:
        hb = await asyncio.wait_for(anext(stream), timeout=1.0)
        assert hb["type"] == "heartbeat"
        assert isinstance(hb["timestamp"], str)

        await bus.publish({"type": "company_started", "company_id": "acme"})
        evt = await asyncio.wait_for(anext(stream), timeout=1.0)
        assert evt == {"type": "company_started", "company_id": "acme"}
    finally:
        await stream.aclose()
    assert bus.subscriber_count == 0
