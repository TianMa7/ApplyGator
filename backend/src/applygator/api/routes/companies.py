"""Company and fetch run audit endpoints."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import APIRouter, Depends, Query

from applygator.api.deps import get_repository, get_scheduler, get_settings
from applygator.core.config import AppSettings
from applygator.core.schemas import CompanyRead as BaseCompanyRead
from applygator.core.schemas import FetchRunRead
from applygator.core.storage import StorageRepository
from applygator.runner import get_next_run_times

router = APIRouter(tags=["companies"])


class CompanyRead(BaseCompanyRead):
    """Serialized company record enriched with live schedule metadata."""

    next_scheduled_run_at: datetime | None = None


@router.get("/companies", response_model=list[CompanyRead], operation_id="listCompanies")
async def list_companies(
    repo: Annotated[StorageRepository, Depends(get_repository)],
    settings: Annotated[AppSettings, Depends(get_settings)],
    scheduler: Annotated[AsyncIOScheduler | None, Depends(get_scheduler)],
    enabled_only: Annotated[bool, Query()] = False,
) -> list[CompanyRead]:
    """List configured companies with effective poll cadence and next scheduled run time."""
    companies = await repo.list_companies(enabled_only=enabled_only)
    next_runs = get_next_run_times(scheduler) if scheduler is not None else {}

    result: list[CompanyRead] = []
    for company in companies:
        effective_interval = (
            company.poll_interval_hours
            if company.poll_interval_hours and company.poll_interval_hours > 0
            else settings.default_poll_interval_hours
        )
        next_run = next_runs.get(company.id) if company.enabled else None
        result.append(
            CompanyRead(
                id=company.id,
                name=company.name,
                careers_url=company.careers_url,
                fetcher_type=company.fetcher_type,
                enabled=company.enabled,
                poll_interval_hours=effective_interval,
                size_tier=company.size_tier,
                next_scheduled_run_at=next_run,
            )
        )
    return result


@router.get("/fetch-runs", response_model=list[FetchRunRead], operation_id="listFetchRuns")
async def list_fetch_runs(
    repo: Annotated[StorageRepository, Depends(get_repository)],
    company_id: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    latest_only: Annotated[bool, Query()] = False,
) -> list[FetchRunRead]:
    """List recent fetch run audit logs, or the single latest run per company."""
    if latest_only:
        runs = await repo.list_latest_fetch_runs_per_company()
        if company_id is not None:
            return [run for run in runs if run.company_id == company_id]
        return runs
    return await repo.list_fetch_runs(company_id=company_id, limit=limit)
