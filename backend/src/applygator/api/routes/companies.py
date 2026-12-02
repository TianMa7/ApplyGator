"""Company and fetch run audit endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from applygator.api.deps import get_repository
from applygator.core.schemas import CompanyRead, FetchRunRead
from applygator.core.storage import StorageRepository

router = APIRouter(tags=["companies"])


@router.get("/companies", response_model=list[CompanyRead], operation_id="listCompanies")
async def list_companies(
    repo: Annotated[StorageRepository, Depends(get_repository)],
    enabled_only: Annotated[bool, Query()] = False,
) -> list[CompanyRead]:
    """List configured companies."""
    return await repo.list_companies(enabled_only=enabled_only)


@router.get("/fetch-runs", response_model=list[FetchRunRead], operation_id="listFetchRuns")
async def list_fetch_runs(
    repo: Annotated[StorageRepository, Depends(get_repository)],
    company_id: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[FetchRunRead]:
    """List recent fetch run audit logs."""
    return await repo.list_fetch_runs(company_id=company_id, limit=limit)
