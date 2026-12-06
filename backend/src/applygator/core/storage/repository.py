"""Repository gateway encapsulating all SQLAlchemy queries and persistence."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime

from sqlalchemy import ColumnElement, exists, func, literal, or_, select, text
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
    WorkType,
)
from applygator.core.storage.models import Company, FetchRun, Job


def _escape_like(value: str) -> str:
    """Escape SQL LIKE wildcards (\\, %, _) so user input matches literally."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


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


def _decode_str_list(raw: str | None) -> list[str]:
    """Safely decode a JSON string list column into list[str]."""
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    return [item for item in parsed if isinstance(item, str)]


def _decode_int_list(raw: str | None) -> list[int]:
    """Safely decode a JSON integer list column into list[int]."""
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    result: list[int] = []
    for item in parsed:
        if isinstance(item, bool):
            continue
        if isinstance(item, int):
            result.append(item)
        elif isinstance(item, str) and item.strip().isdigit():
            result.append(int(item.strip()))
    return result


def _job_to_summary(row: Job) -> JobSummary:
    """Serialize a Job ORM row into JobSummary with decoded v1.2.0 JSON lists."""
    summary = JobSummary.model_validate(row)
    return summary.model_copy(
        update={
            "internship_terms": _decode_str_list(row.internship_terms_json),
            "duration_months": _decode_int_list(row.duration_months_json),
            "disciplines": _decode_str_list(row.disciplines_json),
        }
    )


def _job_to_detail(row: Job) -> JobDetail:
    """Serialize a Job ORM row into JobDetail with decoded v1.2.0 JSON lists."""
    detail = JobDetail.model_validate(row)
    return detail.model_copy(
        update={
            "internship_terms": _decode_str_list(row.internship_terms_json),
            "duration_months": _decode_int_list(row.duration_months_json),
            "disciplines": _decode_str_list(row.disciplines_json),
        }
    )


class StorageRepository:
    """Single database gateway for ApplyGator."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sessionmaker = sessionmaker

    async def ping(self) -> bool:
        """Verify database connectivity with a lightweight SELECT 1."""
        async with self._sessionmaker() as session:
            result = await session.execute(text("SELECT 1"))
            return result.scalar() == 1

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
                                size_tier=cfg.size_tier,
                            )
                        )
                    else:
                        existing.name = cfg.name
                        existing.careers_url = cfg.careers_url
                        existing.fetcher_type = cfg.fetcher_type
                        existing.config_json = config_json
                        existing.enabled = cfg.enabled
                        existing.poll_interval_hours = cfg.poll_interval_hours
                        existing.size_tier = cfg.size_tier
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
                            select(Job)
                            .options(defer(Job.raw_description))
                            .where(Job.company_id == company_id)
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
                prior_active_ids: set[int] = {
                    job.id
                    for job in existing_jobs
                    if job.is_active or job.company_state == JobCompanyState.ACTIVE.value
                }
                prior_active_count = len(prior_active_ids)

                seen_existing_ids: set[int] = set()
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
                            department=raw.department,
                            team=raw.team,
                            employment_type=raw.employment_type,
                            workplace_type=raw.workplace_type,
                            pay_min=raw.pay_min,
                            pay_max=raw.pay_max,
                            pay_currency=raw.pay_currency,
                            pay_period=raw.pay_period,
                            pay_raw=raw.pay_raw,
                            company_state=JobCompanyState.ACTIVE.value,
                            missed_runs=0,
                            missed_sync_count=0,
                            is_active=True,
                            enrichment_status=EnrichmentStatus.PENDING.value,
                        )
                        session.add(job)
                        if job.external_job_id is not None:
                            by_external_id[job.external_job_id] = job
                        by_canonical_url[job.canonical_url] = job
                        new_jobs_count += 1
                    else:
                        if matched.id is not None:
                            seen_existing_ids.add(matched.id)
                        matched.last_seen_at = finished_at
                        matched.title = raw.title
                        if raw.canonical_url != matched.canonical_url:
                            url_owner = by_canonical_url.get(raw.canonical_url)
                            if url_owner is None or url_owner is matched:
                                if by_canonical_url.get(matched.canonical_url) is matched:
                                    del by_canonical_url[matched.canonical_url]
                                matched.canonical_url = raw.canonical_url
                                by_canonical_url[raw.canonical_url] = matched
                        if (
                            raw.external_job_id is not None
                            and raw.external_job_id != matched.external_job_id
                        ):
                            ext_owner = by_external_id.get(raw.external_job_id)
                            if ext_owner is None or ext_owner is matched:
                                if (
                                    matched.external_job_id is not None
                                    and by_external_id.get(matched.external_job_id) is matched
                                ):
                                    del by_external_id[matched.external_job_id]
                                matched.external_job_id = raw.external_job_id
                                by_external_id[raw.external_job_id] = matched
                        if resolved_location is not None:
                            matched.location = resolved_location
                        if raw.posted_date is not None:
                            matched.posted_date = raw.posted_date
                        if raw.department is not None:
                            matched.department = raw.department
                        if raw.team is not None:
                            matched.team = raw.team
                        if raw.employment_type is not None:
                            matched.employment_type = raw.employment_type
                        if raw.workplace_type is not None:
                            matched.workplace_type = raw.workplace_type
                        if raw.pay_min is not None:
                            matched.pay_min = raw.pay_min
                        if raw.pay_max is not None:
                            matched.pay_max = raw.pay_max
                        if raw.pay_currency is not None:
                            matched.pay_currency = raw.pay_currency
                        if raw.pay_period is not None:
                            matched.pay_period = raw.pay_period
                        if raw.pay_raw is not None:
                            matched.pay_raw = raw.pay_raw
                        matched.company_state = JobCompanyState.ACTIVE.value
                        matched.missed_runs = 0
                        matched.missed_sync_count = 0
                        matched.is_active = True
                        if matched.description_hash != desc_hash:
                            matched.raw_description = raw.raw_description
                            matched.description_hash = desc_hash
                            matched.enrichment_status = EnrichmentStatus.PENDING.value

                # Anomaly check before touching expiration state
                matched_prior_active = len(prior_active_ids & seen_existing_ids)
                is_anomaly = (
                    prior_active_count > anomaly_min_active_jobs
                    and (prior_active_count - matched_prior_active) / prior_active_count
                    > anomaly_drop_threshold
                )

                if not is_anomaly:
                    for job in existing_jobs:
                        if job.id not in seen_existing_ids and job.id in prior_active_ids:
                            job.missed_sync_count += 1
                            job.missed_runs = job.missed_sync_count
                            if job.missed_sync_count >= expiration_missed_runs:
                                job.is_active = False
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

    async def list_jobs(
        self,
        filters: JobFilterParams | None = None,
        *,
        is_active: bool | None = True,
        is_internship: bool | None = None,
        min_internship_probability: float | None = None,
        terms: list[str] | None = None,
        duration_months: list[int] | None = None,
        disciplines: list[str] | None = None,
        workplace_types: list[str] | None = None,
        countries: list[str] | None = None,
        us_citizen_required: bool | None = None,
        exclude_us_citizen_required: bool = False,
        pay_min: float | None = None,
        pay_period: str | None = None,
        company_ids: list[str] | None = None,
    ) -> JobListResponse:
        """Return paginated lightweight job summaries using server-side SQL filters."""
        effective_filters = filters if filters is not None else JobFilterParams()
        company_state_explicit = (
            filters is not None and "company_state" in filters.model_fields_set
        )
        is_active_explicit_on_filter = (
            filters is not None and "is_active" in filters.model_fields_set
        )
        effective_is_active = (
            is_active
            if is_active is not True or not is_active_explicit_on_filter
            else effective_filters.is_active
        )
        effective_is_internship = (
            is_internship if is_internship is not None else effective_filters.is_internship
        )
        effective_min_prob = (
            min_internship_probability
            if min_internship_probability is not None
            else effective_filters.min_internship_probability
        )
        effective_terms = terms if terms is not None else effective_filters.terms
        effective_durations = (
            duration_months
            if duration_months is not None
            else effective_filters.duration_months
        )
        effective_disciplines = (
            disciplines if disciplines is not None else effective_filters.disciplines
        )
        effective_workplace = (
            workplace_types
            if workplace_types is not None
            else effective_filters.workplace_types
        )
        effective_pay_min = (
            pay_min if pay_min is not None else effective_filters.pay_min
        )
        effective_pay_period = (
            pay_period if pay_period is not None else effective_filters.pay_period
        )

        async with self._sessionmaker() as session:
            conditions: list[ColumnElement[bool]] = []
            if effective_filters.company_id is not None:
                conditions.append(Job.company_id == effective_filters.company_id)
            if company_ids is not None:
                conditions.append(Job.company_id.in_(company_ids))
            elif effective_filters.size_tiers:
                requested_tiers = [
                    tier.strip()
                    for tier in effective_filters.size_tiers
                    if tier and tier.strip()
                ]
                if requested_tiers:
                    conditions.append(
                        Job.company_id.in_(
                            select(Company.id).where(Company.size_tier.in_(requested_tiers))
                        )
                    )
            if effective_filters.location is not None:
                loc_pattern = f"%{_escape_like(effective_filters.location)}%"
                conditions.append(Job.location.ilike(loc_pattern, escape="\\"))

            if company_state_explicit:
                if effective_filters.company_state is not None:
                    conditions.append(
                        Job.company_state == effective_filters.company_state.value
                    )
                if effective_is_active is False:
                    conditions.append(Job.is_active.is_(False))
            elif effective_is_active is not None:
                conditions.append(Job.is_active.is_(effective_is_active))

            if effective_filters.status is not None:
                conditions.append(Job.status == effective_filters.status.value)
            if effective_filters.is_saved is not None:
                conditions.append(Job.is_saved.is_(effective_filters.is_saved))
            if effective_filters.search:
                pattern = f"%{_escape_like(effective_filters.search)}%"
                conditions.append(
                    or_(
                        Job.title.ilike(pattern, escape="\\"),
                        Job.location.ilike(pattern, escape="\\"),
                        Job.department.ilike(pattern, escape="\\"),
                    )
                )

            if effective_is_internship is not None:
                conditions.append(Job.is_internship.is_(effective_is_internship))
            if effective_min_prob is not None:
                conditions.append(
                    Job.internship_probability >= effective_min_prob
                )
            if effective_terms:
                lowered_terms = [term.lower() for term in effective_terms]
                json_terms = func.json_each(Job.internship_terms_json).table_valued("value")
                conditions.append(
                    exists(
                        select(literal(1))
                        .select_from(json_terms)
                        .where(func.lower(json_terms.c.value).in_(lowered_terms))
                    )
                )
            if effective_durations:
                json_durations = func.json_each(Job.duration_months_json).table_valued(
                    "value"
                )
                conditions.append(
                    exists(
                        select(literal(1))
                        .select_from(json_durations)
                        .where(json_durations.c.value.in_(effective_durations))
                    )
                )
            if effective_disciplines:
                lowered_disciplines = [disc.lower() for disc in effective_disciplines]
                json_disciplines = func.json_each(Job.disciplines_json).table_valued(
                    "value"
                )
                conditions.append(
                    exists(
                        select(literal(1))
                        .select_from(json_disciplines)
                        .where(
                            func.lower(json_disciplines.c.value).in_(lowered_disciplines)
                        )
                    )
                )
            if effective_workplace:
                lowered_workplace = [wt.lower() for wt in effective_workplace]
                conditions.append(func.lower(Job.workplace_type).in_(lowered_workplace))
            effective_countries = (
                countries if countries is not None else effective_filters.countries
            )
            if effective_countries:
                lowered_countries = [c.strip().lower() for c in effective_countries if c.strip()]
                if lowered_countries:
                    conditions.append(func.lower(Job.country).in_(lowered_countries))
            effective_us_citizen = (
                us_citizen_required
                if us_citizen_required is not None
                else effective_filters.us_citizen_required
            )
            effective_exclude_us_citizen = (
                exclude_us_citizen_required or effective_filters.exclude_us_citizen_required
            )
            if effective_us_citizen is not None:
                conditions.append(Job.us_citizen_required.is_(effective_us_citizen))
            elif effective_exclude_us_citizen:
                conditions.append(
                    or_(
                        Job.us_citizen_required.is_(False),
                        Job.us_citizen_required.is_(None),
                    )
                )
            if effective_pay_min is not None:
                conditions.append(
                    or_(Job.pay_min >= effective_pay_min, Job.pay_max >= effective_pay_min)
                )
            if effective_pay_period is not None:
                conditions.append(func.lower(Job.pay_period) == effective_pay_period.lower())

            count_stmt = select(func.count(Job.id)).where(*conditions)
            total = int((await session.execute(count_stmt)).scalar_one())

            stmt = (
                select(Job)
                .options(defer(Job.raw_description))
                .where(*conditions)
                .order_by(Job.first_seen_at.desc(), Job.id.desc())
                .limit(effective_filters.limit)
                .offset(effective_filters.offset)
            )
            rows = (await session.execute(stmt)).scalars().all()
            return JobListResponse(
                items=[_job_to_summary(row) for row in rows],
                total=total,
                limit=effective_filters.limit,
                offset=effective_filters.offset,
            )

    async def get_job(self, job_id: int) -> JobDetail | None:
        """Fetch a single job with full raw description."""
        async with self._sessionmaker() as session:
            job = await session.get(Job, job_id)
            if job is None:
                return None
            return _job_to_detail(job)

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
                return _job_to_detail(job)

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
            return [_job_to_detail(row) for row in rows]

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
            return [_job_to_detail(row) for row in rows]

    async def apply_enrichment(
        self, job_id: int, fields: EnrichedFields, status: EnrichmentStatus
    ) -> None:
        """Persist normalized fields and update enrichment status."""
        async with self._sessionmaker() as session:
            async with session.begin():
                job = await session.get(Job, job_id)
                if job is None:
                    return
                if fields.location is not None and not job.location:
                    job.location = fields.location
                if (
                    fields.workplace_type is not None
                    and fields.workplace_type != WorkType.UNKNOWN
                    and job.workplace_type is None
                ):
                    job.workplace_type = fields.workplace_type.value
                job.enrichment_status = status.value

    async def apply_decision_enrichment(
        self,
        job_id: int,
        *,
        is_internship: bool | None = None,
        internship_probability: float | None = None,
        internship_terms: list[str] | None = None,
        duration_months: list[int] | None = None,
        disciplines: list[str] | None = None,
        country: str | None = None,
        us_citizen_required: bool | None = None,
        decision_model_version: str | None = None,
        workplace_type: str | None = None,
        pay_min: float | None = None,
        pay_max: float | None = None,
        pay_currency: str | None = None,
        pay_period: str | None = None,
        pay_raw: str | None = None,
        enrichment_status: EnrichmentStatus = EnrichmentStatus.DONE,
    ) -> None:
        """Persist v1.2.0 decision classification and non-clobbering metadata fallbacks."""
        async with self._sessionmaker() as session:
            async with session.begin():
                job = await session.get(Job, job_id)
                if job is None:
                    return
                if is_internship is not None:
                    job.is_internship = is_internship
                if internship_probability is not None:
                    job.internship_probability = internship_probability
                if internship_terms is not None:
                    job.internship_terms_json = json.dumps(internship_terms)
                if duration_months is not None:
                    job.duration_months_json = json.dumps(duration_months)
                if disciplines is not None:
                    job.disciplines_json = json.dumps(disciplines)
                if country is not None:
                    job.country = country
                if us_citizen_required is not None:
                    job.us_citizen_required = us_citizen_required
                if decision_model_version is not None:
                    job.decision_model_version = decision_model_version
                # Fallback extractions: only populate when structured ATS value is absent.
                if workplace_type is not None and job.workplace_type is None:
                    job.workplace_type = workplace_type
                if pay_min is not None and job.pay_min is None:
                    job.pay_min = pay_min
                if pay_max is not None and job.pay_max is None:
                    job.pay_max = pay_max
                if pay_currency is not None and job.pay_currency is None:
                    job.pay_currency = pay_currency
                if pay_period is not None and job.pay_period is None:
                    job.pay_period = pay_period
                if pay_raw is not None and job.pay_raw is None:
                    job.pay_raw = pay_raw
                job.enrichment_status = enrichment_status.value

    async def apply_full_enrichment(
        self,
        job_id: int,
        fields: EnrichedFields,
        *,
        enrichment_status: EnrichmentStatus = EnrichmentStatus.DONE,
    ) -> None:
        """Atomically persist Stage 1/2A/2B enrichment fields and status in one transaction."""
        async with self._sessionmaker() as session:
            async with session.begin():
                job = await session.get(Job, job_id)
                if job is None:
                    return
                if fields.location is not None and not job.location:
                    job.location = fields.location
                if (
                    fields.workplace_type is not None
                    and fields.workplace_type != WorkType.UNKNOWN
                    and job.workplace_type is None
                ):
                    job.workplace_type = fields.workplace_type.value
                if fields.is_internship is not None:
                    job.is_internship = fields.is_internship
                if fields.internship_probability is not None:
                    job.internship_probability = fields.internship_probability
                if fields.decision_model_version is not None:
                    job.internship_terms_json = json.dumps(fields.internship_terms)
                    job.duration_months_json = json.dumps(fields.duration_months)
                    job.disciplines_json = json.dumps(fields.disciplines)
                    job.decision_model_version = fields.decision_model_version
                if fields.country is not None:
                    job.country = fields.country
                if fields.us_citizen_required is not None:
                    job.us_citizen_required = fields.us_citizen_required
                if fields.pay_min is not None and job.pay_min is None:
                    job.pay_min = fields.pay_min
                if fields.pay_max is not None and job.pay_max is None:
                    job.pay_max = fields.pay_max
                if fields.pay_currency is not None and job.pay_currency is None:
                    job.pay_currency = fields.pay_currency
                if fields.pay_period is not None and job.pay_period is None:
                    job.pay_period = fields.pay_period
                if fields.pay_raw is not None and job.pay_raw is None:
                    job.pay_raw = fields.pay_raw
                job.enrichment_status = enrichment_status.value

    async def list_jobs_for_reenrich(
        self,
        *,
        company_id: str | None = None,
        only_missing_decision: bool = True,
        force: bool = False,
        after_id: int = 0,
        limit: int = 50,
    ) -> list[JobDetail]:
        """Return a keyset-paginated batch of full JobDetail rows for re-enrichment."""
        async with self._sessionmaker() as session:
            conditions: list[ColumnElement[bool]] = [Job.id > after_id]
            if company_id is not None:
                conditions.append(Job.company_id == company_id)
            if not force:
                if only_missing_decision:
                    conditions.append(Job.decision_model_version.is_(None))
                else:
                    conditions.append(
                        or_(
                            Job.enrichment_status != EnrichmentStatus.DONE.value,
                            Job.decision_model_version.is_(None),
                        )
                    )
            stmt = (
                select(Job)
                .where(*conditions)
                .order_by(Job.id.asc())
                .limit(limit)
            )
            rows = (await session.execute(stmt)).scalars().all()
            return [_job_to_detail(row) for row in rows]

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

    async def list_latest_fetch_runs_per_company(self) -> list[FetchRunRead]:
        """Return the single most recent FetchRun per company_id."""
        async with self._sessionmaker() as session:
            latest_ids_subq = (
                select(func.max(FetchRun.id).label("max_id"))
                .group_by(FetchRun.company_id)
                .subquery()
            )
            stmt = (
                select(FetchRun)
                .where(FetchRun.id.in_(select(latest_ids_subq.c.max_id)))
                .order_by(FetchRun.started_at.desc(), FetchRun.id.desc())
            )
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
