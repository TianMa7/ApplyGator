"""APScheduler 3.x AsyncIOScheduler configuration."""

from __future__ import annotations

from collections.abc import Callable

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from applygator.core.config import CompanyConfig
from applygator.runner.orchestrator import AlreadyRunningError, SyncOrchestrator


def create_scheduler(
    orchestrator: SyncOrchestrator,
    companies_provider: Callable[[], list[CompanyConfig]],
    interval_hours: int = 6,
) -> AsyncIOScheduler:
    """Create a configured APScheduler 3.x AsyncIOScheduler."""
    scheduler = AsyncIOScheduler()

    async def _scheduled_job() -> None:
        try:
            await orchestrator.run_once(companies_provider())
        except AlreadyRunningError:
            pass

    scheduler.add_job(
        _scheduled_job,
        trigger="interval",
        hours=interval_hours,
        id="applygator_poll",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=300,
    )
    return scheduler
