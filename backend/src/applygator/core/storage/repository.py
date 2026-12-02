"""Repository gateway encapsulating all SQLAlchemy queries and persistence."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import defer

from applygator.core.config import CompanyConfig
from applygator.core.schemas import (
    CompanyRead,
    EnrichedFields,
    EnrichmentStatus,
    FetchOutcome,
    FetchRunRead,
    FetchRunStatus,
    JobCompanyState,
    JobDetail,
    JobFilterParams,
    JobListResponse,
    JobSummary,
    JobUserUpdate,
    RawJob,
)
from applygator.core.storage.models import Company, FetchRun, Job


def _compute_description_hash(raw_description: str) -> str:
    return hashlib.sha256(raw_description.encode("utf-8")).hexdigest()


def _resolve_location(raw: RawJob) -> str | None:
    """Resolve persisted location text from RawJob.location or RawJob.locations."""
    if raw.location:
        return raw.location
    if raw.locations:
        cleaned = [loc.strip() for loc in raw.locations if loc and loc.strip()]
        if cleaned:
            return "; ".join(dict.fromkeys(cleaned))
    return None


class StorageRepository:
    """Single database gateway for ApplyGator."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sessionmaker = sessionmaker

    async def upsert_companies(self, configs: list[CompanyConfig]) -> int:
        """Upsert configured companies into SQLite and return count processed."""
        async with self._sessionmaker() as session:
            async with session.begin():
                for cfg in configs:
                    existing = await session.get(Company, cfg.id)
                    config_json = json.dumps(cfg.config, sort_keys=True)
                    if existing is None:
                        session.add(
                            Company(
                                id=cfg.id,
                                name=cfg.name,
                                careers_url=cfg.careers_url,
                                fetcher_type=cfg.fetcher_type,
                                config_json=config_json,
                                enabled=cfg.enabled,
                                poll_interval_hours=cfg.poll_interval_hours,
                            )
                        )
                    else:
                        existing.name = cfg.name
                        existing.careers_url = cfg.careers_url
                        existing.fetcher_type = cfg.fetcher_type
                        existing.config_json = config_json
                        existing.enabled = cfg.enabled
                        existing.poll_interval_hours = cfg.poll_interval_hours
        return len(configs)

    async def list_companies(self, enabled_only: bool = False) -> list[CompanyRead]:
        """Return configured companies."""
        async with self._sessionmaker() as session:
            stmt = select(Company).order_by(Company.name.asc())
            if enabled_only:
                stmt = stmt.where(Company.enabled.is_(True))
            rows = (await session.execute(stmt)).scalars().all()
            return [CompanyRead.model_validate(row) for row in rows]

    async def sync_fetch_outcome(
        self,
        company_id: str,
        outcome: FetchOutcome,
        started_at: datetime,
        *,
        anomaly_drop_threshold: float = 0.8,
        anomaly_min_active_jobs: int = 5,
        expiration_missed_runs: int = 2,
    ) -> FetchRunRead:
        """Sync fetched jobs, enforce deduplication, and apply safe expiration."""
        finished_at = datetime.now(UTC)

        async with self._sessionmaker() as session:
            async with session.begin():
                if outcome.error is not None:
                    run = FetchRun(
                        company_id=company_id,
                        started_at=started_at,
                        finished_at=finished_at,
                        status=FetchRunStatus.FAILED.value,
                        jobs_found=len(outcome.jobs),
                        new_jobs=0,
                        error_message=outcome.error,
                    )
                    session.add(run)
                    await session.flush()
                    return FetchRunRead.model_validate(run)

                existing_jobs = (
                    (
                        await session.execute(
                            select(Job).where(Job.company_id == company_id)
                        )
                    )
                    .scalars()
                    .all()
                )

                by_external_id: dict[str, Job] = {
                    job.external_job_id: job
                    for job in existing_jobs
                    if job.external_job_id is not None
                }
                by_canonical_url: dict[str, Job] = {
                    job.canonical_url: job for job in existing_jobs
                }
                prior_active_count = sum(
                    1
                    for job in existing_jobs
                    if job.company_state == JobCompanyState.ACTIVE.value
                )

                seen_ids: set[int] = set()
                new_jobs_count = 0

                for raw in outcome.jobs:
                    desc_hash = _compute_description_hash(raw.raw_description)
                    resolved_location = _resolve_location(raw)
                    matched: Job | None = None
                    if raw.external_job_id is not None:
                        matched = by_external_id.get(raw.external_job_id)
                    if matched is None:
                        matched = by_canonical_url.get(raw.canonical_url)

                    if matched is None:
                        job = Job(
                            company_id=company_id,
                            external_job_id=raw.external_job_id,
                            canonical_url=raw.canonical_url,
                            raw_description=raw.raw_description,
                            description_hash=desc_hash,
                            first_seen_at=finished_at,
                            last_seen_at=finished_at,
                            title=raw.title,
                            location=resolved_location,
                            posted_date=raw.posted_date,
                            company_state=JobCompanyState.ACTIVE.value,
                            missed_runs=0,
                            enrichment_status=EnrichmentStatus.PENDING.value,
                        )
                        session.add(job)
                        await session.flush()
                        seen_ids.add(job.id)
                        if job.external_job_id is not None:
                            by_external_id[job.external_job_id] = job
                        by_canonical_url[job.canonical_url] = job
                        new_jobs_count += 1
                    else:
                        seen_ids.add(matched.id)
                        matched.last_seen_at = finished_at
                        matched.title = raw.title
                        matched.canonical_url = raw.canonical_url
                        if raw.external_job_id is not None:
                            matched.external_job_id = raw.external_job_id
                        if resolved_location is not None:
                            matched.location = resolved_location
                        if raw.posted_date is not None:
                            matched.posted_date = raw.posted_date
                        matched.company_state = JobCompanyState.ACTIVE.value
                        matched.missed_runs = 0
                        if matched.description_hash != desc_hash:
                            matched.raw_description = raw.raw_description
                            matched.description_hash = desc_hash
                            matched.enrichment_status = EnrichmentStatus.PENDING.value

                # Anomaly check before touching expiration state
                matched_prior_active = sum(
                    1
                    for job in existing_jobs
                    if job.company_state == JobCompanyState.ACTIVE.value and job.id in seen_ids
                )
                is_anomaly = (
                    prior_active_count > anomaly_min_active_jobs
                    and (prior_active_count - matched_prior_active) / prior_active_count
                    > anomaly_drop_threshold
                )

                if not is_anomaly:
                    for job in existing_jobs:
                        if (
                            job.id not in seen_ids
                            and job.company_state == JobCompanyState.ACTIVE.value
                        ):
                            job.missed_runs += 1
                            if job.missed_runs >= expiration_missed_runs:
                                job.company_state = JobCompanyState.EXPIRED.value

                run_status = (
                    FetchRunStatus.ANOMALY_DETECTED
                    if is_anomaly
                    else FetchRunStatus.SUCCESS
                )
                run = FetchRun(
                    company_id=company_id,
                    started_at=started_at,
                    finished_at=finished_at,
                    status=run_status.value,
                    jobs_found=len(outcome.jobs),
                    new_jobs=new_jobs_count,
                    error_message=(
                        "Anomaly drop exceeded threshold; expiration frozen"
                        if is_anomaly
                        else None
                    ),
                )
                session.add(run)
                await session.flush()
                return FetchRunRead.model_validate(run)

    async def list_jobs(self, filters: JobFilterParams) -> JobListResponse:
        """Return paginated lightweight job summaries using server-side SQL filters."""
        async with self._sessionmaker() as session:
            conditions = []
            if filters.company_id is not None:
                conditions.append(Job.company_id == filters.company_id)
            if filters.role is not None:
                conditions.append(Job.role.ilike(f"%{filters.role}%"))
            if filters.position_type is not None:
                conditions.append(Job.position_type == filters.position_type.value)
            if filters.work_type is not None:
                conditions.append(Job.work_type == filters.work_type.value)
            if filters.location is not None:
                conditions.append(Job.location.ilike(f"%{filters.location}%"))
            if filters.duration is not None:
                conditions.append(Job.duration.ilike(f"%{filters.duration}%"))
            if filters.company_state is not None:
                conditions.append(Job.company_state == filters.company_state.value)
            if filters.status is not None:
                conditions.append(Job.status == filters.status.value)
            if filters.is_saved is not None:
                conditions.append(Job.is_saved.is_(filters.is_saved))
            if filters.search:
                pattern = f"%{filters.search}%"
                conditions.append(
                    or_(
                        Job.title.ilike(pattern),
                        Job.location.ilike(pattern),
                        Job.role.ilike(pattern),
                    )
                )

            count_stmt = select(func.count(Job.id)).where(*conditions)
            total = int((await session.execute(count_stmt)).scalar_one())

            stmt = (
                select(Job)
                .options(defer(Job.raw_description))
                .where(*conditions)
                .order_by(Job.first_seen_at.desc(), Job.id.desc())
                .limit(filters.limit)
                .offset(filters.offset)
            )
            rows = (await session.execute(stmt)).scalars().all()
            return JobListResponse(
                items=[JobSummary.model_validate(row) for row in rows],
                total=total,
                limit=filters.limit,
                offset=filters.offset,
            )

    async def get_job(self, job_id: int) -> JobDetail | None:
        """Fetch a single job with full raw description."""
        async with self._sessionmaker() as session:
            job = await session.get(Job, job_id)
            if job is None:
                return None
            return JobDetail.model_validate(job)

    async def update_job_user_state(
        self, job_id: int, patch: JobUserUpdate
    ) -> JobDetail | None:
        """Atomically update user-owned job state columns."""
        async with self._sessionmaker() as session:
            async with session.begin():
                job = await session.get(Job, job_id)
                if job is None:
                    return None
                if patch.status is not None:
                    job.status = patch.status.value
                if patch.is_saved is not None:
                    job.is_saved = patch.is_saved
                await session.flush()
                return JobDetail.model_validate(job)

    async def get_pending_enrichment_jobs(self, limit: int = 50) -> list[JobDetail]:
        """Pull pending jobs for enrichment."""
        async with self._sessionmaker() as session:
            stmt = (
                select(Job)
                .where(Job.enrichment_status == EnrichmentStatus.PENDING.value)
                .order_by(Job.first_seen_at.desc(), Job.id.asc())
                .limit(limit)
            )
            rows = (await session.execute(stmt)).scalars().all()
            return [JobDetail.model_validate(row) for row in rows]

    async def get_retryable_enrichment_jobs(self, limit: int = 50) -> list[JobDetail]:
        """Pull pending or previously failed jobs for enrichment/retry."""
        async with self._sessionmaker() as session:
            stmt = (
                select(Job)
                .where(
                    Job.enrichment_status.in_(
                        [EnrichmentStatus.PENDING.value, EnrichmentStatus.FAILED.value]
                    )
                )
                .order_by(Job.first_seen_at.desc(), Job.id.asc())
                .limit(limit)
            )
            rows = (await session.execute(stmt)).scalars().all()
            return [JobDetail.model_validate(row) for row in rows]

    async def apply_enrichment(
        self, job_id: int, fields: EnrichedFields, status: EnrichmentStatus
    ) -> None:
        """Persist normalized fields and update enrichment status."""
        async with self._sessionmaker() as session:
            async with session.begin():
                job = await session.get(Job, job_id)
                if job is None:
                    return
                if fields.role is not None:
                    job.role = fields.role
                if fields.position_type is not None:
                    job.position_type = fields.position_type.value
                if fields.work_type is not None:
                    job.work_type = fields.work_type.value
                if fields.duration is not None:
                    job.duration = fields.duration
                if fields.location is not None and not job.location:
                    job.location = fields.location
                job.enrichment_status = status.value

    async def list_fetch_runs(
        self, company_id: str | None = None, limit: int = 50
    ) -> list[FetchRunRead]:
        """Return recent fetch run audit entries."""
        async with self._sessionmaker() as session:
            stmt = select(FetchRun).order_by(FetchRun.started_at.desc(), FetchRun.id.desc())
            if company_id is not None:
                stmt = stmt.where(FetchRun.company_id == company_id)
            stmt = stmt.limit(limit)
            rows = (await session.execute(stmt)).scalars().all()
            return [FetchRunRead.model_validate(row) for row in rows]

    async def get_latest_fetch_run_times(self) -> dict[str, datetime]:
        """Return the most recent FetchRun.started_at timestamp (UTC-aware) per company_id."""
        async with self._sessionmaker() as session:
            stmt = select(
                FetchRun.company_id,
                func.max(FetchRun.started_at),
            ).group_by(FetchRun.company_id)
            rows = (await session.execute(stmt)).all()
            result: dict[str, datetime] = {}
            for company_id, started_at in rows:
                if started_at is None:
                    continue
                dt = (
                    started_at.replace(tzinfo=UTC)
                    if started_at.tzinfo is None
                    else started_at.astimezone(UTC)
                )
                result[str(company_id)] = dt
            return result
