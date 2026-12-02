"""Health check endpoint."""

from __future__ import annotations

from fastapi import APIRouter

from applygator import __version__
from applygator.core.schemas import HealthResponse

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse, operation_id="getHealth")
async def get_health() -> HealthResponse:
    """Return service health and version."""
    return HealthResponse(status="ok", version=__version__)
