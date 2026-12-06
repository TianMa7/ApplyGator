"""SQLAlchemy 2.1 ORM models."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utc_now() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(UTC)


class Base(DeclarativeBase):
    """Declarative base for all ApplyGator ORM models."""


class Company(Base):
    """Monitored company career page."""

    __tablename__ = "companies"

    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    careers_url: Mapped[str] = mapped_column(String(1024), nullable=False)
    fetcher_type: Mapped[str] = mapped_column(String(128), nullable=False)
    config_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    poll_interval_hours: Mapped[int] = mapped_column(Integer, nullable=False, default=6)
    size_tier: Mapped[str | None] = mapped_column(String(16), nullable=True)


class Job(Base):
    """Aggregated job posting with raw, normalized, company, user, and pipeline state."""

    __tablename__ = "jobs"
    __table_args__ = (
        UniqueConstraint("company_id", "external_job_id", name="uq_jobs_company_external_id"),
        UniqueConstraint("company_id", "canonical_url", name="uq_jobs_company_canonical_url"),
        Index("ix_jobs_filter", "company_state", "status"),
        Index("ix_jobs_enrichment_status", "enrichment_status"),
        Index("ix_jobs_is_internship", "is_internship"),
        Index("ix_jobs_is_active", "is_active"),
        Index("ix_jobs_country", "country"),
        Index("ix_jobs_us_citizen_required", "us_citizen_required"),
        Index("ix_jobs_v12_facets", "is_active", "is_internship", "workplace_type", "pay_min"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    company_id: Mapped[str] = mapped_column(
        String(128),
        ForeignKey("companies.id", ondelete="CASCADE"),
        nullable=False,
    )
    external_job_id: Mapped[str | None] = mapped_column(String(256), nullable=True)
    canonical_url: Mapped[str] = mapped_column(String(2048), nullable=False)

    # Raw fields
    raw_description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    description_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    # Normalized fields
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    location: Mapped[str | None] = mapped_column(Text, nullable=True)
    posted_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Structured ATS / raw metadata fields (v1.2.0)
    department: Mapped[str | None] = mapped_column(String(256), nullable=True)
    team: Mapped[str | None] = mapped_column(String(256), nullable=True)
    employment_type: Mapped[str | None] = mapped_column(String(128), nullable=True)
    workplace_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    pay_min: Mapped[float | None] = mapped_column(Float, nullable=True)
    pay_max: Mapped[float | None] = mapped_column(Float, nullable=True)
    pay_currency: Mapped[str | None] = mapped_column(String(8), nullable=True)
    pay_period: Mapped[str | None] = mapped_column(String(16), nullable=True)
    pay_raw: Mapped[str | None] = mapped_column(String(256), nullable=True)

    # Decision classification fields (v1.2.0)
    is_internship: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    internship_probability: Mapped[float | None] = mapped_column(Float, nullable=True)
    internship_terms_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    duration_months_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    disciplines_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    country: Mapped[str | None] = mapped_column(String(16), nullable=True)
    us_citizen_required: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    decision_model_version: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # Company lifecycle state
    company_state: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    missed_runs: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    missed_sync_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    # User state
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="unseen")
    is_saved: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    # Pipeline state
    enrichment_status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")


class FetchRun(Base):
    """Audit log for each company fetch execution."""

    __tablename__ = "fetch_runs"
    __table_args__ = (Index("ix_fetch_runs_company_started", "company_id", "started_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    company_id: Mapped[str] = mapped_column(
        String(128),
        ForeignKey("companies.id", ondelete="CASCADE"),
        nullable=False,
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    jobs_found: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    new_jobs: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
