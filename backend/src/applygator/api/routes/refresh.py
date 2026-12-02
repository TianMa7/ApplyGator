"""Manual refresh trigger and Server-Sent Events (SSE) progress stream."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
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
) -> RefreshTriggerResponse:
    """Trigger an asynchronous fetch + enrich cycle; returns 409 if already running."""
    companies = load_companies_config(Path(settings.companies_config_path))
    try:
        orchestrator.start_background(companies)
    except AlreadyRunningError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    return RefreshTriggerResponse(started=True, message="Refresh started.")


@router.get("/events", operation_id="streamRefreshEvents")
async def stream_refresh_events(
    bus: Annotated[EventBus, Depends(get_event_bus)],
) -> StreamingResponse:
    """Stream refresh progress events over Server-Sent Events (SSE)."""

    async def _event_stream() -> AsyncIterator[str]:
        async for event in bus.subscribe():
            yield f"data: {json.dumps(event)}\n\n"

    return StreamingResponse(_event_stream(), media_type="text/event-stream")
