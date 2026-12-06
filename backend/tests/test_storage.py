"""Offline unit tests for StorageRepository, deduplication, and safe expiration."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from applygator.core.config import CompanyConfig
from applygator.core.schemas import (
    EnrichedFields,
    EnrichmentStatus,
    FetchOutcome,
    FetchRunStatus,
    FetchStats,
    JobCompanyState,
    JobFilterParams,
    JobUserStatus,
    JobUserUpdate,
    RawJob,
    WorkType,
)
from applygator.core.storage import create_engine_and_sessionmaker, init_db
from applygator.core.storage.models import Job
from sqlalchemy import select, text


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
        EnrichedFields(workplace_type=WorkType.REMOTE),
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


async def test_idempotent_v11_sqlite_migration_preserves_saved_and_applied(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "v11_legacy.db"
    engine, sessionmaker = create_engine_and_sessionmaker(f"sqlite+aiosqlite:///{db_path}")

    # Create a simulated v1.1.0 schema missing all v1.2.0 columns
    async with engine.begin() as conn:
        await conn.execute(
            text(
                """
                CREATE TABLE companies (
                    id VARCHAR(128) PRIMARY KEY,
                    name VARCHAR(256) NOT NULL,
                    careers_url VARCHAR(1024) NOT NULL,
                    fetcher_type VARCHAR(128) NOT NULL,
                    config_json TEXT NOT NULL DEFAULT '{}',
                    enabled BOOLEAN NOT NULL DEFAULT 1,
                    poll_interval_hours INTEGER NOT NULL DEFAULT 6
                )
                """
            )
        )
        await conn.execute(
            text(
                """
                CREATE TABLE jobs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    company_id VARCHAR(128) NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                    external_job_id VARCHAR(256),
                    canonical_url VARCHAR(2048) NOT NULL,
                    raw_description TEXT NOT NULL DEFAULT '',
                    description_hash VARCHAR(64) NOT NULL,
                    first_seen_at DATETIME NOT NULL,
                    last_seen_at DATETIME NOT NULL,
                    title VARCHAR(512) NOT NULL,
                    role VARCHAR(256),
                    position_type VARCHAR(64),
                    location TEXT,
                    work_type VARCHAR(64),
                    duration VARCHAR(128),
                    posted_date DATETIME,
                    company_state VARCHAR(32) NOT NULL DEFAULT 'active',
                    missed_runs INTEGER NOT NULL DEFAULT 0,
                    status VARCHAR(32) NOT NULL DEFAULT 'unseen',
                    is_saved BOOLEAN NOT NULL DEFAULT 0,
                    enrichment_status VARCHAR(32) NOT NULL DEFAULT 'pending'
                )
                """
            )
        )
        await conn.execute(
            text(
                """
                INSERT INTO companies (id, name, careers_url, fetcher_type)
                VALUES ('acme', 'Acme Corp', 'https://acme.example.com/careers', 'greenhouse')
                """
            )
        )
        await conn.execute(
            text(
                """
                INSERT INTO jobs (
                    company_id, external_job_id, canonical_url, raw_description,
                    description_hash, first_seen_at, last_seen_at, title,
                    company_state, missed_runs, status, is_saved, enrichment_status
                ) VALUES
                (
                    'acme', 'legacy-1', 'https://acme.example.com/jobs/1', 'Desc 1',
                    'hash1', '2026-01-01 00:00:00', '2026-01-02 00:00:00', 'SWE Intern',
                    'active', 0, 'applied', 1, 'done'
                ),
                (
                    'acme', 'legacy-2', 'https://acme.example.com/jobs/2', 'Desc 2',
                    'hash2', '2026-01-01 00:00:00', '2026-01-02 00:00:00', 'ML Intern',
                    'expired', 2, 'viewed', 1, 'done'
                )
                """
            )
        )

    try:
        # Run init_db (which runs migrate_sqlite_schema) twice to verify idempotency
        await init_db(engine)
        await init_db(engine)

        async with engine.connect() as conn:
            cols = {
                str(row[1])
                for row in (await conn.execute(text("PRAGMA table_info(jobs)"))).fetchall()
            }
            indexes = {
                str(row[1])
                for row in (await conn.execute(text("PRAGMA index_list(jobs)"))).fetchall()
            }

        expected_cols = {
            "department",
            "team",
            "employment_type",
            "workplace_type",
            "pay_min",
            "pay_max",
            "pay_currency",
            "pay_period",
            "pay_raw",
            "is_internship",
            "internship_probability",
            "internship_terms_json",
            "duration_months_json",
            "disciplines_json",
            "country",
            "us_citizen_required",
            "decision_model_version",
            "last_seen_at",
            "missed_sync_count",
            "is_active",
        }
        assert expected_cols.issubset(cols)
        assert {
            "ix_jobs_v12_facets",
            "ix_jobs_is_internship",
            "ix_jobs_is_active",
            "ix_jobs_country",
            "ix_jobs_us_citizen_required",
        }.issubset(indexes)

        async with sessionmaker() as session:
            rows = (
                await session.execute(select(Job).order_by(Job.external_job_id.asc()))
            ).scalars().all()
        assert len(rows) == 2

        row1, row2 = rows
        assert row1.status == "applied"
        assert row1.is_saved is True
        assert row1.is_active is True
        assert row1.missed_sync_count == 0
        assert row1.internship_terms_json == "[]"
        assert row1.duration_months_json == "[]"
        assert row1.disciplines_json == "[]"

        assert row2.status == "viewed"
        assert row2.is_saved is True
        assert row2.is_active is False
        assert row2.missed_sync_count == 2
    finally:
        await engine.dispose()


async def test_closed_job_expiry_reappearance_and_user_state_preservation(
    repo_and_engine,
) -> None:
    repo, _ = repo_and_engine
    now = datetime.now(UTC)

    j1 = RawJob(
        external_job_id="j1",
        canonical_url="https://acme.example.com/jobs/1",
        title="Backend Intern",
    )
    j2 = RawJob(
        external_job_id="j2",
        canonical_url="https://acme.example.com/jobs/2",
        title="Frontend Intern",
    )
    await repo.sync_fetch_outcome("acme", FetchOutcome(jobs=[j1, j2]), now)

    listing = await repo.list_jobs()
    j2_id = next(item.id for item in listing.items if item.external_job_id == "j2")
    await repo.update_job_user_state(
        j2_id, JobUserUpdate(status=JobUserStatus.APPLIED, is_saved=True)
    )

    # 1 missed sync: stays active
    await repo.sync_fetch_outcome("acme", FetchOutcome(jobs=[j1]), now)
    active_after_1 = await repo.list_jobs(is_active=True)
    assert {item.external_job_id for item in active_after_1.items} == {"j1", "j2"}

    # 2 consecutive missed syncs: flips is_active=False, preserves row and Saved/Applied state
    await repo.sync_fetch_outcome("acme", FetchOutcome(jobs=[j1]), now)
    active_after_2 = await repo.list_jobs(is_active=True)
    inactive_after_2 = await repo.list_jobs(is_active=False)
    assert {item.external_job_id for item in active_after_2.items} == {"j1"}
    assert {item.external_job_id for item in inactive_after_2.items} == {"j2"}

    j2_detail = await repo.get_job(j2_id)
    assert j2_detail is not None
    assert j2_detail.status == JobUserStatus.APPLIED
    assert j2_detail.is_saved is True
    assert j2_detail.company_state == JobCompanyState.EXPIRED

    # Re-appearance resets missed_sync_count=0 and is_active=True, keeping user state
    await repo.sync_fetch_outcome("acme", FetchOutcome(jobs=[j1, j2]), now)
    active_after_reappear = await repo.list_jobs(is_active=True)
    assert {item.external_job_id for item in active_after_reappear.items} == {"j1", "j2"}
    j2_reappeared = await repo.get_job(j2_id)
    assert j2_reappeared is not None
    assert j2_reappeared.missed_runs == 0
    assert j2_reappeared.company_state == JobCompanyState.ACTIVE
    assert j2_reappeared.status == JobUserStatus.APPLIED
    assert j2_reappeared.is_saved is True


async def test_raw_job_v12_metadata_persistence_and_decision_enrichment(
    repo_and_engine,
) -> None:
    repo, _ = repo_and_engine
    now = datetime.now(UTC)

    initial = RawJob(
        external_job_id="meta-1",
        canonical_url="https://acme.example.com/jobs/meta-1",
        title="Software Engineering Intern",
        department="Engineering",
        team="Core Infra",
        employment_type="Intern",
        workplace_type="hybrid",
        pay_min=45.0,
        pay_max=55.0,
        pay_currency="USD",
        pay_period="hourly",
        pay_raw="$45 - $55 / hr",
    )
    await repo.sync_fetch_outcome("acme", FetchOutcome(jobs=[initial]), now)

    # Subsequent fetch omitting optional metadata preserves existing non-null values
    minimal_update = RawJob(
        external_job_id="meta-1",
        canonical_url="https://acme.example.com/jobs/meta-1",
        title="Software Engineering Intern",
    )
    await repo.sync_fetch_outcome("acme", FetchOutcome(jobs=[minimal_update]), now)

    job_id = (await repo.list_jobs()).items[0].id
    await repo.apply_decision_enrichment(
        job_id,
        is_internship=True,
        internship_probability=0.95,
        internship_terms=["Summer 2026"],
        duration_months=[4],
        disciplines=["SWE", "Infra"],
        decision_model_version="gemini-decision-1",
        workplace_type="remote",  # should NOT clobber existing ATS "hybrid"
        pay_min=30.0,  # should NOT clobber existing ATS 45.0
    )

    # Filter checks confirm ATS values were preserved and decision outputs persisted
    hybrid_matches = await repo.list_jobs(workplace_types=["hybrid"], pay_min=50.0)
    assert hybrid_matches.total == 1
    remote_matches = await repo.list_jobs(workplace_types=["remote"])
    assert remote_matches.total == 0


async def test_list_jobs_v12_multi_facet_filters(repo_and_engine) -> None:
    repo, _ = repo_and_engine
    now = datetime.now(UTC)
    await repo.upsert_companies(
        [
            CompanyConfig(
                id="beta",
                name="Beta Labs",
                careers_url="https://beta.example.com/careers",
                fetcher_type="lever",
                size_tier="1-50",
            )
        ]
    )

    await repo.sync_fetch_outcome(
        "acme",
        FetchOutcome(
            jobs=[
                RawJob(
                    external_job_id="a1",
                    canonical_url="https://acme.example.com/jobs/a1",
                    title="ML Research Intern",
                    workplace_type="remote",
                    pay_min=50.0,
                    pay_max=60.0,
                    pay_currency="USD",
                    pay_period="hourly",
                ),
                RawJob(
                    external_job_id="a2",
                    canonical_url="https://acme.example.com/jobs/a2",
                    title="Senior Backend Engineer",
                    workplace_type="onsite",
                    pay_min=180000.0,
                    pay_max=220000.0,
                    pay_currency="USD",
                    pay_period="yearly",
                ),
                RawJob(
                    external_job_id="a3",
                    canonical_url="https://acme.example.com/jobs/a3",
                    title="Closed Fall Intern",
                    workplace_type="hybrid",
                    pay_min=35.0,
                    pay_max=40.0,
                    pay_currency="USD",
                    pay_period="hourly",
                ),
            ]
        ),
        now,
    )
    await repo.sync_fetch_outcome(
        "beta",
        FetchOutcome(
            jobs=[
                RawJob(
                    external_job_id="b1",
                    canonical_url="https://beta.example.com/jobs/b1",
                    title="Fullstack Co-op",
                    workplace_type="hybrid",
                    pay_min=42.0,
                    pay_max=48.0,
                    pay_currency="CAD",
                    pay_period="hourly",
                )
            ]
        ),
        now,
    )

    all_jobs = await repo.list_jobs(is_active=None)
    by_ext = {j.external_job_id: j.id for j in all_jobs.items}

    await repo.apply_decision_enrichment(
        by_ext["a1"],
        is_internship=True,
        internship_probability=0.92,
        internship_terms=["Summer 2026", "Fall 2026"],
        duration_months=[4, 8],
        disciplines=["ML", "Data"],
        country="CA",
        us_citizen_required=False,
        decision_model_version="gemini-decision-1",
    )
    await repo.apply_decision_enrichment(
        by_ext["a2"],
        is_internship=False,
        internship_probability=0.05,
        internship_terms=[],
        duration_months=[],
        disciplines=["SWE"],
        country="US",
        us_citizen_required=True,
        decision_model_version="gemini-decision-1",
    )
    await repo.apply_decision_enrichment(
        by_ext["a3"],
        is_internship=True,
        internship_probability=0.80,
        internship_terms=["Fall 2026"],
        duration_months=[4],
        disciplines=["SWE"],
        country="Other",
        decision_model_version="gemini-decision-1",
    )
    await repo.apply_decision_enrichment(
        by_ext["b1"],
        is_internship=True,
        internship_probability=0.60,
        internship_terms=["Winter 2027"],
        duration_months=[14],
        disciplines=["SWE", "Frontend"],
        country="US",
        decision_model_version="gemini-decision-1",
    )

    # Expire a3 with 2 missed syncs
    keep_a1_a2 = FetchOutcome(
        jobs=[
            RawJob(
                external_job_id="a1",
                canonical_url="https://acme.example.com/jobs/a1",
                title="ML Research Intern",
            ),
            RawJob(
                external_job_id="a2",
                canonical_url="https://acme.example.com/jobs/a2",
                title="Senior Backend Engineer",
            ),
        ]
    )
    await repo.sync_fetch_outcome("acme", keep_a1_a2, now)
    await repo.sync_fetch_outcome("acme", keep_a1_a2, now)

    # is_active filter
    assert {j.external_job_id for j in (await repo.list_jobs(is_active=True)).items} == {
        "a1",
        "a2",
        "b1",
    }
    assert {j.external_job_id for j in (await repo.list_jobs(is_active=False)).items} == {"a3"}
    assert {j.external_job_id for j in (await repo.list_jobs(is_active=None)).items} == {
        "a1",
        "a2",
        "a3",
        "b1",
    }

    # is_internship & min_internship_probability
    assert {j.external_job_id for j in (await repo.list_jobs(is_internship=True)).items} == {
        "a1",
        "b1",
    }
    assert {j.external_job_id for j in (await repo.list_jobs(is_internship=False)).items} == {
        "a2"
    }
    assert {
        j.external_job_id
        for j in (await repo.list_jobs(min_internship_probability=0.75)).items
    } == {"a1"}

    # terms (case-insensitive)
    assert {
        j.external_job_id for j in (await repo.list_jobs(terms=["summer 2026"])).items
    } == {"a1"}
    assert {
        j.external_job_id
        for j in (await repo.list_jobs(is_active=None, terms=["Fall 2026"])).items
    } == {"a1", "a3"}

    # duration_months: exact integer match (4 must NOT match 14)
    assert {
        j.external_job_id for j in (await repo.list_jobs(duration_months=[4])).items
    } == {"a1"}
    assert {
        j.external_job_id for j in (await repo.list_jobs(duration_months=[14])).items
    } == {"b1"}

    # disciplines
    assert {
        j.external_job_id for j in (await repo.list_jobs(disciplines=["ml"])).items
    } == {"a1"}
    assert {
        j.external_job_id for j in (await repo.list_jobs(disciplines=["SWE"])).items
    } == {"a2", "b1"}

    # workplace_types
    assert {
        j.external_job_id
        for j in (await repo.list_jobs(workplace_types=["remote", "hybrid"])).items
    } == {"a1", "b1"}

    # pay_min + pay_period
    assert {
        j.external_job_id
        for j in (await repo.list_jobs(pay_min=45.0, pay_period="hourly")).items
    } == {"a1", "b1"}
    assert {
        j.external_job_id
        for j in (await repo.list_jobs(pay_min=55.0, pay_period="hourly")).items
    } == {"a1"}

    # company_ids (for size_tier filtering)
    assert {
        j.external_job_id for j in (await repo.list_jobs(company_ids=["beta"])).items
    } == {"b1"}
    assert (await repo.list_jobs(company_ids=[])).total == 0

    # countries filter (case-insensitive)
    assert {
        j.external_job_id for j in (await repo.list_jobs(countries=["ca"])).items
    } == {"a1"}
    assert {
        j.external_job_id for j in (await repo.list_jobs(countries=["CA", "US"])).items
    } == {"a1", "a2", "b1"}

    # us_citizen_required & exclude_us_citizen_required (keeps False and NULL, excludes True)
    assert {
        j.external_job_id for j in (await repo.list_jobs(us_citizen_required=True)).items
    } == {"a2"}
    assert {
        j.external_job_id for j in (await repo.list_jobs(us_citizen_required=False)).items
    } == {"a1"}
    assert {
        j.external_job_id
        for j in (await repo.list_jobs(exclude_us_citizen_required=True)).items
    } == {"a1", "b1"}


async def test_storage_wave0_hardening(repo_and_engine) -> None:
    """Verify ping, LIKE wildcard escaping, unified JobFilterParams, size_tier, and URL safety."""
    repo, _engine = repo_and_engine
    assert await repo.ping() is True

    await repo.upsert_companies(
        [
            CompanyConfig(
                id="small_co",
                name="Small Co",
                careers_url="https://small.example.com",
                fetcher_type="greenhouse",
                size_tier="1-50",
            )
        ]
    )
    companies = {c.id: c for c in await repo.list_companies()}
    assert companies["small_co"].size_tier == "1-50"

    now = datetime.now(UTC)
    await repo.sync_fetch_outcome(
        "small_co",
        FetchOutcome(
            jobs=[
                RawJob(
                    external_job_id="j1",
                    canonical_url="https://small.example.com/jobs/1",
                    title="100% Remote C_Plus Engineer",
                    raw_description="desc 1",
                    location="Toronto, ON",
                ),
                RawJob(
                    external_job_id="j2",
                    canonical_url="https://small.example.com/jobs/2",
                    title="Regular Backend Engineer",
                    raw_description="desc 2",
                    location="Waterloo, ON",
                ),
            ]
        ),
        started_at=now,
    )

    # LIKE wildcard escaping: '%' and '_' match literally
    pct_res = await repo.list_jobs(JobFilterParams(search="100%"))
    assert [j.external_job_id for j in pct_res.items] == ["j1"]
    underscore_res = await repo.list_jobs(JobFilterParams(search="C_Plus"))
    assert [j.external_job_id for j in underscore_res.items] == ["j1"]

    # size_tiers filter directly via JobFilterParams in SQLite
    tier_res = await repo.list_jobs(JobFilterParams(size_tiers=["1-50"]))
    assert {j.external_job_id for j in tier_res.items} == {"j1", "j2"}
    assert (await repo.list_jobs(JobFilterParams(size_tiers=["1000+"]))).total == 0

    # URL-swap collision safety: j1 trying to take j2's URL must not crash with IntegrityError
    run = await repo.sync_fetch_outcome(
        "small_co",
        FetchOutcome(
            jobs=[
                RawJob(
                    external_job_id="j1",
                    canonical_url="https://small.example.com/jobs/2",
                    title="100% Remote C_Plus Engineer",
                    raw_description="desc 1",
                ),
                RawJob(
                    external_job_id="j2",
                    canonical_url="https://small.example.com/jobs/2",
                    title="Regular Backend Engineer",
                    raw_description="desc 2",
                ),
            ]
        ),
        started_at=now,
    )
    assert run.status == FetchRunStatus.SUCCESS

    # Atomic apply_full_enrichment + unified JobFilterParams(is_internship=True)
    j1 = next(j for j in tier_res.items if j.external_job_id == "j1")
    await repo.apply_full_enrichment(
        j1.id,
        EnrichedFields(
            is_internship=True,
            internship_probability=0.92,
            internship_terms=["Summer 2027"],
            duration_months=[4],
            disciplines=["software"],
            country="CA",
            us_citizen_required=False,
            decision_model_version="gemini-decision-1",
        ),
        enrichment_status=EnrichmentStatus.DONE,
    )
    intern_res = await repo.list_jobs(JobFilterParams(is_internship=True, terms=["Summer 2027"]))
    assert [j.external_job_id for j in intern_res.items] == ["j1"]

    # Streaming list_jobs_for_reenrich only returns jobs missing decision_model_version
    missing = await repo.list_jobs_for_reenrich(company_id="small_co", only_missing_decision=True)
    assert [j.external_job_id for j in missing] == ["j2"]

