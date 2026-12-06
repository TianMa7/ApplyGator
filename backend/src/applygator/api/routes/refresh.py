"""Manual refresh trigger and Server-Sent Events (SSE) progress stream."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse

from applygator.api.deps import get_event_bus, get_orchestrator, get_settings
from applygator.core.config import AppSettings, load_companies_config
from applygator.core.schemas import RefreshTriggerResponse
from applygator.runner import AlreadyRunningError, EventBus, SyncOrchestrator

router = APIRouter(prefix="/refresh", tags=["refresh"])


@router.post(
    "",
    response_model=RefreshTriggerResponse,
    status_code=status.HTTP_202_ACCEPTED,
    operation_id="triggerRefresh",
)
async def trigger_refresh(
    orchestrator: Annotated[SyncOrchestrator, Depends(get_orchestrator)],
    settings: Annotated[AppSettings, Depends(get_settings)],
    company_id: Annotated[str | None, Query()] = None,
) -> RefreshTriggerResponse:
    """Trigger an asynchronous fetch + enrich cycle; returns 409 if already running."""
    companies = await asyncio.to_thread(
        load_companies_config, Path(settings.companies_config_path)
    )
    target_ids: list[str] | None = None
    if company_id is not None:
        if not any(company.id == company_id for company in companies):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Company '{company_id}' not found.",
            )
        target_ids = [company_id]

    try:
        orchestrator.start_background(companies, company_ids=target_ids)
    except AlreadyRunningError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    message = (
        f"Refresh started for {company_id}."
        if company_id is not None
        else "Refresh started."
    )
    return RefreshTriggerResponse(started=True, message=message)


@router.get("/events", operation_id="streamRefreshEvents")
async def stream_refresh_events(
    bus: Annotated[EventBus, Depends(get_event_bus)],
) -> StreamingResponse:
    """Stream refresh progress events over Server-Sent Events (SSE)."""

    async def _event_stream() -> AsyncIterator[str]:
        async for event in bus.subscribe():
            yield f"data: {json.dumps(event)}\n\n"

    return StreamingResponse(
        _event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
