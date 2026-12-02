"""Offline unit tests for StorageRepository, deduplication, and safe expiration."""

from __future__ import annotations

from datetime import UTC, datetime

from applygator.core.config import CompanyConfig
from applygator.core.schemas import (
    EnrichedFields,
    EnrichmentStatus,
    FetchOutcome,
    FetchRunStatus,
    FetchStats,
    JobCompanyState,
    JobFilterParams,
    PositionType,
    RawJob,
    WorkType,
)
from sqlalchemy import text


async def test_sqlite_wal_and_foreign_keys_enabled(repo_and_engine) -> None:
    _, engine = repo_and_engine
    async with engine.connect() as conn:
        journal_mode = (await conn.execute(text("PRAGMA journal_mode"))).scalar_one()
        foreign_keys = (await conn.execute(text("PRAGMA foreign_keys"))).scalar_one()
    assert str(journal_mode).lower() == "wal"
    assert int(foreign_keys) == 1


async def test_dedup_and_unchanged_description_preserves_enrichment(repo_and_engine) -> None:
    repo, _ = repo_and_engine
    now = datetime.now(UTC)

    outcome1 = FetchOutcome(
        jobs=[
            RawJob(
                external_job_id="ext-1",
                canonical_url="https://acme.example.com/jobs/1",
                title="Software Engineer",
                raw_description="Build backend services.",
                location="Remote",
            ),
            RawJob(
                external_job_id=None,
                canonical_url="https://acme.example.com/jobs/2",
                title="ML Intern",
                raw_description="Summer internship.",
                location="New York, NY",
            ),
        ],
        stats=FetchStats(pages_fetched=1, jobs_found=2, duration_ms=10),
    )
    run1 = await repo.sync_fetch_outcome("acme", outcome1, now)
    assert run1.status == FetchRunStatus.SUCCESS
    assert run1.new_jobs == 2

    listing = await repo.list_jobs(JobFilterParams())
    assert listing.total == 2
    first_id = listing.items[0].id
    await repo.apply_enrichment(
        first_id,
        EnrichedFields(
            role="Backend",
            position_type=PositionType.FULL_TIME,
            work_type=WorkType.REMOTE,
        ),
        EnrichmentStatus.DONE,
    )

    # Second run with identical descriptions should not reset enrichment_status
    run2 = await repo.sync_fetch_outcome("acme", outcome1, now)
    assert run2.new_jobs == 0
    detail = await repo.get_job(first_id)
    assert detail is not None
    assert detail.enrichment_status == EnrichmentStatus.DONE

    # Third run with changed description resets enrichment_status to pending
    outcome3 = FetchOutcome(
        jobs=[
            RawJob(
                external_job_id="ext-1",
                canonical_url="https://acme.example.com/jobs/1",
                title="Software Engineer",
                raw_description="Updated job description!",
                location="Remote",
            ),
            RawJob(
                external_job_id=None,
                canonical_url="https://acme.example.com/jobs/2",
                title="ML Intern",
                raw_description="Summer internship.",
                location="New York, NY",
            ),
        ]
    )
    await repo.sync_fetch_outcome("acme", outcome3, now)
    updated = await repo.list_jobs(JobFilterParams())
    ext1 = next(j for j in updated.items if j.external_job_id == "ext-1")
    assert ext1.enrichment_status == EnrichmentStatus.PENDING


async def test_safe_expiration_two_misses_and_failed_fetch_guard(repo_and_engine) -> None:
    repo, _ = repo_and_engine
    now = datetime.now(UTC)

    initial = FetchOutcome(
        jobs=[
            RawJob(
                external_job_id="j1",
                canonical_url="https://acme.example.com/jobs/1",
                title="Job 1",
            ),
            RawJob(
                external_job_id="j2",
                canonical_url="https://acme.example.com/jobs/2",
                title="Job 2",
            ),
        ]
    )
    await repo.sync_fetch_outcome("acme", initial, now)

    # Failed fetch must not increment missed_runs or expire jobs
    failed = FetchOutcome(jobs=[], error="timeout")
    run_fail = await repo.sync_fetch_outcome("acme", failed, now)
    assert run_fail.status == FetchRunStatus.FAILED
    active_after_fail = await repo.list_jobs(JobFilterParams(company_state=JobCompanyState.ACTIVE))
    assert active_after_fail.total == 2

    # Miss 1: j2 is missing, stays active with missed_runs == 1
    only_j1 = FetchOutcome(jobs=[initial.jobs[0]])
    await repo.sync_fetch_outcome("acme", only_j1, now)
    active_after_miss1 = await repo.list_jobs(JobFilterParams(company_state=JobCompanyState.ACTIVE))
    assert active_after_miss1.total == 2

    # Miss 2: j2 flips to expired
    await repo.sync_fetch_outcome("acme", only_j1, now)
    active_after_miss2 = await repo.list_jobs(JobFilterParams(company_state=JobCompanyState.ACTIVE))
    expired_after_miss2 = await repo.list_jobs(
        JobFilterParams(company_state=JobCompanyState.EXPIRED)
    )
    assert active_after_miss2.total == 1
    assert expired_after_miss2.total == 1
    assert expired_after_miss2.items[0].external_job_id == "j2"


async def test_anomaly_drop_freezes_expiration(repo_and_engine) -> None:
    repo, _ = repo_and_engine
    now = datetime.now(UTC)

    ten_jobs = FetchOutcome(
        jobs=[
            RawJob(
                external_job_id=f"j{i}",
                canonical_url=f"https://acme.example.com/jobs/{i}",
                title=f"Engineer {i}",
            )
            for i in range(10)
        ]
    )
    await repo.sync_fetch_outcome("acme", ten_jobs, now)

    # Drop from 10 to 1 (90% drop > 80% threshold, prior active 10 > 5)
    one_job = FetchOutcome(jobs=[ten_jobs.jobs[0]])
    run_anom = await repo.sync_fetch_outcome("acme", one_job, now)
    assert run_anom.status == FetchRunStatus.ANOMALY_DETECTED

    # Repeat once more: all 10 must remain active because expiration was frozen
    run_anom2 = await repo.sync_fetch_outcome("acme", one_job, now)
    assert run_anom2.status == FetchRunStatus.ANOMALY_DETECTED
    active = await repo.list_jobs(JobFilterParams(company_state=JobCompanyState.ACTIVE))
    assert active.total == 10


async def test_multi_location_storage_exceeding_256_chars(repo_and_engine) -> None:
    repo, _ = repo_and_engine
    now = datetime.now(UTC)

    many_locations = [
        f"Office City {i}, State {i % 50:02d}, United States" for i in range(15)
    ]
    expected_joined = "; ".join(many_locations)
    assert len(expected_joined) > 256

    outcome = FetchOutcome(
        jobs=[
            RawJob(
                external_job_id="multi-loc-1",
                canonical_url="https://acme.example.com/jobs/multi-loc-1",
                title="Staff Distributed Systems Engineer",
                raw_description="Build global systems.",
                locations=many_locations,
                department="Infrastructure",
                employment_type="Full-Time",
                work_type_hint="hybrid",
            )
        ]
    )
    run = await repo.sync_fetch_outcome("acme", outcome, now)
    assert run.status == FetchRunStatus.SUCCESS
    assert run.new_jobs == 1

    listing = await repo.list_jobs(JobFilterParams(location="Office City 14"))
    assert listing.total == 1
    assert listing.items[0].location == expected_joined
    assert len(listing.items[0].location or "") > 256


async def test_get_retryable_enrichment_jobs_includes_pending_and_failed(repo_and_engine) -> None:
    repo, _ = repo_and_engine
    now = datetime.now(UTC)

    outcome = FetchOutcome(
        jobs=[
            RawJob(
                external_job_id="e1",
                canonical_url="https://acme.example.com/jobs/e1",
                title="Job Pending",
            ),
            RawJob(
                external_job_id="e2",
                canonical_url="https://acme.example.com/jobs/e2",
                title="Job Failed",
            ),
            RawJob(
                external_job_id="e3",
                canonical_url="https://acme.example.com/jobs/e3",
                title="Job Done",
            ),
        ]
    )
    await repo.sync_fetch_outcome("acme", outcome, now)
    listing = await repo.list_jobs(JobFilterParams())
    by_ext = {j.external_job_id: j.id for j in listing.items}

    await repo.apply_enrichment(by_ext["e2"], EnrichedFields(), EnrichmentStatus.FAILED)
    await repo.apply_enrichment(
        by_ext["e3"], EnrichedFields(role="Backend"), EnrichmentStatus.DONE
    )

    pending_only = await repo.get_pending_enrichment_jobs()
    assert {j.external_job_id for j in pending_only} == {"e1"}

    retryable = await repo.get_retryable_enrichment_jobs()
    assert {j.external_job_id for j in retryable} == {"e1", "e2"}


async def test_get_latest_fetch_run_times_returns_utc_aware_max_per_company(
    repo_and_engine,
) -> None:
    repo, _ = repo_and_engine
    await repo.upsert_companies(
        [
            CompanyConfig(
                id="beta",
                name="Beta Inc",
                careers_url="https://beta.example.com/careers",
                fetcher_type="lever",
            )
        ]
    )

    assert await repo.get_latest_fetch_run_times() == {}

    t1 = datetime(2026, 6, 1, 10, 0, 0, tzinfo=UTC)
    t2 = datetime(2026, 6, 1, 12, 30, 0, tzinfo=UTC)
    t3 = datetime(2026, 6, 1, 11, 15, 0, tzinfo=UTC)

    await repo.sync_fetch_outcome("acme", FetchOutcome(jobs=[]), t1)
    await repo.sync_fetch_outcome("acme", FetchOutcome(jobs=[]), t2)
    await repo.sync_fetch_outcome("beta", FetchOutcome(jobs=[]), t3)

    latest = await repo.get_latest_fetch_run_times()
    assert set(latest.keys()) == {"acme", "beta"}
    assert latest["acme"] == t2
    assert latest["beta"] == t3
    assert latest["acme"].tzinfo == UTC
    assert latest["beta"].tzinfo == UTC
