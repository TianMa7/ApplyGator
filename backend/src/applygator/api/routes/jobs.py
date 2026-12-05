"""Server-side filtered job listing, detail, and user-state update endpoints."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status

from applygator.api.deps import get_repository, get_settings
from applygator.core.config import AppSettings, load_companies_config
from applygator.core.schemas import (
    JobCompanyState,
    JobDetail,
    JobFilterParams,
    JobListResponse,
    JobUserStatus,
    JobUserUpdate,
)
from applygator.core.storage import StorageRepository

router = APIRouter(prefix="/jobs", tags=["jobs"])


@router.get("", response_model=JobListResponse, operation_id="listJobs")
async def list_jobs(
    repo: Annotated[StorageRepository, Depends(get_repository)],
    settings: Annotated[AppSettings, Depends(get_settings)],
    company_id: Annotated[str | None, Query()] = None,
    location: Annotated[str | None, Query()] = None,
    company_state: Annotated[JobCompanyState | None, Query()] = None,
    user_status: Annotated[JobUserStatus | None, Query(alias="status")] = None,
    is_saved: Annotated[bool | None, Query()] = None,
    search: Annotated[str | None, Query()] = None,
    is_active: Annotated[bool | None, Query()] = True,
    include_expired: Annotated[bool, Query()] = False,
    is_internship: Annotated[bool | None, Query()] = None,
    min_internship_probability: Annotated[float | None, Query(ge=0.0, le=1.0)] = None,
    terms: Annotated[list[str] | None, Query()] = None,
    duration_months: Annotated[list[int] | None, Query()] = None,
    disciplines: Annotated[list[str] | None, Query()] = None,
    workplace_types: Annotated[list[str] | None, Query()] = None,
    countries: Annotated[list[str] | None, Query()] = None,
    us_citizen_required: Annotated[bool | None, Query()] = None,
    exclude_us_citizen_required: Annotated[bool, Query()] = False,
    pay_min: Annotated[float | None, Query()] = None,
    pay_period: Annotated[str | None, Query()] = None,
    size_tiers: Annotated[list[str] | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> JobListResponse:
    """List jobs using server-side SQL filtering and pagination."""
    resolved_company_ids: list[str] | None = None
    if size_tiers:
        requested_tiers = {tier.strip() for tier in size_tiers if tier and tier.strip()}
        if requested_tiers:
            configured = load_companies_config(Path(settings.companies_config_path))
            matched_ids = [
                company.id
                for company in configured
                if company.size_tier in requested_tiers
            ]
            if company_id is not None:
                matched_ids = [cid for cid in matched_ids if cid == company_id]
            if not matched_ids:
                return JobListResponse(items=[], total=0, limit=limit, offset=offset)
            resolved_company_ids = matched_ids

    effective_is_active = None if include_expired else is_active

    filter_kwargs: dict[str, object] = {
        "company_id": company_id,
        "location": location,
        "status": user_status,
        "is_saved": is_saved,
        "search": search,
        "is_active": effective_is_active,
        "is_internship": is_internship,
        "min_internship_probability": min_internship_probability,
        "terms": terms,
        "duration_months": duration_months,
        "disciplines": disciplines,
        "workplace_types": workplace_types,
        "countries": countries,
        "us_citizen_required": us_citizen_required,
        "exclude_us_citizen_required": exclude_us_citizen_required,
        "pay_min": pay_min,
        "pay_period": pay_period,
        "size_tiers": size_tiers,
        "limit": limit,
        "offset": offset,
    }
    if company_state is not None:
        filter_kwargs["company_state"] = company_state

    filters = JobFilterParams.model_validate(filter_kwargs)
    return await repo.list_jobs(
        filters,
        is_active=effective_is_active,
        is_internship=is_internship,
        min_internship_probability=min_internship_probability,
        terms=terms,
        duration_months=duration_months,
        disciplines=disciplines,
        workplace_types=workplace_types,
        countries=countries,
        us_citizen_required=us_citizen_required,
        exclude_us_citizen_required=exclude_us_citizen_required,
        pay_min=pay_min,
        pay_period=pay_period,
        company_ids=resolved_company_ids,
    )


@router.get("/{job_id}", response_model=JobDetail, operation_id="getJob")
async def get_job(
    job_id: int,
    repo: Annotated[StorageRepository, Depends(get_repository)],
) -> JobDetail:
    """Fetch full details (including raw description) for a single job."""
    job = await repo.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")
    return job


@router.patch("/{job_id}", response_model=JobDetail, operation_id="updateJob")
async def update_job(
    job_id: int,
    patch: JobUserUpdate,
    repo: Annotated[StorageRepository, Depends(get_repository)],
) -> JobDetail:
    """Atomically update user-owned status and/or saved flag for a job."""
    updated = await repo.update_job_user_state(job_id, patch)
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")
    return updated
