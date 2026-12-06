"""Health check endpoint."""

from __future__ import annotations

from fastapi import APIRouter, Request, Response, status

from applygator import __version__
from applygator.core.schemas import HealthResponse
from applygator.core.storage import StorageRepository

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse, operation_id="getHealth")
async def get_health(request: Request, response: Response) -> HealthResponse:
    """Return service health and version after checking DB connectivity and scheduler."""
    repo: StorageRepository | None = getattr(request.app.state, "repository", None)
    if repo is not None:
        try:
            db_ok = await repo.ping()
        except Exception:
            db_ok = False
        if not db_ok:
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
            return HealthResponse(status="unhealthy", version=__version__)

    scheduler = getattr(request.app.state, "scheduler", None)
    scheduler_ok = bool(getattr(scheduler, "running", False)) if scheduler is not None else True
    return HealthResponse(
        status="ok" if scheduler_ok else "degraded",
        version=__version__,
    )
