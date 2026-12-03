"""Shared Pydantic schemas and domain enums."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class JobCompanyState(StrEnum):
    ACTIVE = "active"
    EXPIRED = "expired"


class JobUserStatus(StrEnum):
    UNSEEN = "unseen"
    VIEWED = "viewed"
    APPLIED = "applied"
    DISMISSED = "dismissed"


class EnrichmentStatus(StrEnum):
    PENDING = "pending"
    DONE = "done"
    FAILED = "failed"


class FetchRunStatus(StrEnum):
    SUCCESS = "success"
    FAILED = "failed"
    ANOMALY_DETECTED = "anomaly_detected"


class WorkType(StrEnum):
    REMOTE = "remote"
    HYBRID = "hybrid"
    ONSITE = "onsite"
    UNKNOWN = "unknown"


class PositionType(StrEnum):
    INTERN = "intern"
    NEW_GRAD = "new_grad"
    FULL_TIME = "full_time"
    CONTRACT = "contract"
    PART_TIME = "part_time"
    UNKNOWN = "unknown"


class RawJob(BaseModel):
    """Raw job posting produced by a fetcher prior to enrichment."""

    external_job_id: str | None = None
    canonical_url: str
    title: str
    raw_description: str = ""
    location: str | None = None
    locations: list[str] = Field(default_factory=list)
    department: str | None = None
    team: str | None = None
    employment_type: str | None = None
    workplace_type: str | None = None
    work_type_hint: str | None = None
    pay_min: float | None = None
    pay_max: float | None = None
    pay_currency: str | None = None
    pay_period: str | None = None
    pay_raw: str | None = None
    posted_date: datetime | None = None


class FetchStats(BaseModel):
    """Telemetry from a single fetcher execution."""

    pages_fetched: int = 0
    jobs_found: int = 0
    duration_ms: int = 0


class FetchOutcome(BaseModel):
    """Strict fetcher output contract."""

    jobs: list[RawJob] = Field(default_factory=list)
    stats: FetchStats = Field(default_factory=FetchStats)
    error: str | None = None


class EnrichedFields(BaseModel):
    """Normalized fields produced by rules and/or AI enrichment."""

    role: str | None = None
    position_type: PositionType | None = None
    work_type: WorkType | None = None
    duration: str | None = None
    location: str | None = None
    is_internship: bool | None = None
    internship_probability: float | None = None
    internship_terms: list[str] = Field(default_factory=list)
    duration_months: list[int] = Field(default_factory=list)
    disciplines: list[str] = Field(default_factory=list)
    pay_min: float | None = None
    pay_max: float | None = None
    pay_currency: str | None = None
    pay_period: str | None = None
    pay_raw: str | None = None
    decision_model_version: str | None = None


class HealthResponse(BaseModel):
    """Health check response."""

    status: str
    version: str


class CompanyRead(BaseModel):
    """Serialized company record."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    careers_url: str
    fetcher_type: str
    enabled: bool
    poll_interval_hours: int
    size_tier: Literal["1-50", "51-200", "201-1000", "1000+"] | None = None


class JobSummary(BaseModel):
    """Lightweight job summary for list views (excludes raw_description)."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    company_id: str
    external_job_id: str | None
    canonical_url: str
    title: str
    role: str | None
    position_type: PositionType | None
    location: str | None
    work_type: WorkType | None
    duration: str | None
    posted_date: datetime | None
    first_seen_at: datetime
    last_seen_at: datetime
    company_state: JobCompanyState
    status: JobUserStatus
    is_saved: bool
    enrichment_status: EnrichmentStatus
    department: str | None = None
    team: str | None = None
    employment_type: str | None = None
    workplace_type: str | None = None
    pay_min: float | None = None
    pay_max: float | None = None
    pay_currency: str | None = None
    pay_period: str | None = None
    pay_raw: str | None = None
    is_internship: bool | None = None
    internship_probability: float | None = None
    internship_terms: list[str] = Field(default_factory=list)
    duration_months: list[int] = Field(default_factory=list)
    disciplines: list[str] = Field(default_factory=list)
    decision_model_version: str | None = None
    missed_sync_count: int = 0
    is_active: bool = True


class JobDetail(JobSummary):
    """Full job detail including raw description."""

    raw_description: str
    description_hash: str
    missed_runs: int


class JobListResponse(BaseModel):
    """Paginated list of job summaries."""

    items: list[JobSummary]
    total: int
    limit: int
    offset: int


class JobFilterParams(BaseModel):
    """Server-side query filters for job listings."""

    company_id: str | None = None
    role: str | None = None
    position_type: PositionType | None = None
    work_type: WorkType | None = None
    location: str | None = None
    duration: str | None = None
    company_state: JobCompanyState | None = JobCompanyState.ACTIVE
    status: JobUserStatus | None = None
    is_saved: bool | None = None
    search: str | None = None
    is_active: bool | None = True
    is_internship: bool | None = None
    min_internship_probability: float | None = Field(default=None, ge=0.0, le=1.0)
    terms: list[str] | None = None
    duration_months: list[int] | None = None
    disciplines: list[str] | None = None
    workplace_types: list[str] | None = None
    pay_min: float | None = None
    pay_period: str | None = None
    size_tiers: list[str] | None = None
    limit: int = Field(default=50, ge=1, le=200)
    offset: int = Field(default=0, ge=0)


class JobUserUpdate(BaseModel):
    """Patch payload for updating user-controlled job state."""

    status: JobUserStatus | None = None
    is_saved: bool | None = None


class FetchRunRead(BaseModel):
    """Serialized fetch run audit record."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    company_id: str
    started_at: datetime
    finished_at: datetime
    status: FetchRunStatus
    jobs_found: int
    new_jobs: int
    error_message: str | None


class RefreshTriggerResponse(BaseModel):
    """Response when triggering an on-demand refresh."""

    started: bool
    message: str
