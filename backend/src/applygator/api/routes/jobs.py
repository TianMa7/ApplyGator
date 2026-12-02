"""Server-side filtered job listing, detail, and user-state update endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status

from applygator.api.deps import get_repository
from applygator.core.schemas import (
    JobCompanyState,
    JobDetail,
    JobFilterParams,
    JobListResponse,
    JobUserStatus,
    JobUserUpdate,
    PositionType,
    WorkType,
)
from applygator.core.storage import StorageRepository

router = APIRouter(prefix="/jobs", tags=["jobs"])


@router.get("", response_model=JobListResponse, operation_id="listJobs")
async def list_jobs(
    repo: Annotated[StorageRepository, Depends(get_repository)],
    company_id: Annotated[str | None, Query()] = None,
    role: Annotated[str | None, Query()] = None,
    position_type: Annotated[PositionType | None, Query()] = None,
    work_type: Annotated[WorkType | None, Query()] = None,
    location: Annotated[str | None, Query()] = None,
    duration: Annotated[str | None, Query()] = None,
    company_state: Annotated[JobCompanyState | None, Query()] = JobCompanyState.ACTIVE,
    user_status: Annotated[JobUserStatus | None, Query(alias="status")] = None,
    is_saved: Annotated[bool | None, Query()] = None,
    search: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> JobListResponse:
    """List jobs using server-side SQL filtering and pagination."""
    filters = JobFilterParams(
        company_id=company_id,
        role=role,
        position_type=position_type,
        work_type=work_type,
        location=location,
        duration=duration,
        company_state=company_state,
        status=user_status,
        is_saved=is_saved,
        search=search,
        limit=limit,
        offset=offset,
    )
    return await repo.list_jobs(filters)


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
