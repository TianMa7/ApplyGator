"""Single-flight sync orchestrator coordinating fetchers, storage, and enrichment."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

from applygator.core.browser import BrowserBackend
from applygator.core.config import AppSettings, CompanyConfig
from applygator.core.schemas import FetchOutcome, FetchRunRead
from applygator.core.storage import StorageRepository
from applygator.enricher import EnrichmentPipeline
from applygator.fetchers import get_fetcher
from applygator.runner.events import EventBus

logger = logging.getLogger(__name__)


class AlreadyRunningError(RuntimeError):
    """Raised when a sync run is requested while another is already active."""


class SyncOrchestrator:
    """Coordinates company fetching, storage sync, and enrichment under a single-flight guard."""

    def __init__(
        self,
        repository: StorageRepository,
        enrichment: EnrichmentPipeline,
        settings: AppSettings,
        event_bus: EventBus | None = None,
        browser_backend: BrowserBackend | None = None,
    ) -> None:
        self._repo = repository
        self._enrichment = enrichment
        self._settings = settings
        self._events = event_bus or EventBus()
        self._browser_backend = browser_backend
        self._running = False
        self._background_task: asyncio.Task[list[FetchRunRead]] | None = None

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def background_task(self) -> asyncio.Task[list[FetchRunRead]] | None:
        """Return the currently tracked background sync task, if any."""
        return self._background_task

    def _acquire_guard(self) -> None:
        """Atomically acquire the single-flight guard (no awaits between check and set)."""
        if self._running:
            raise AlreadyRunningError("A refresh run is already in progress.")
        self._running = True

    def _on_background_task_done(self, task: asyncio.Task[list[FetchRunRead]]) -> None:
        if self._background_task is task:
            self._background_task = None
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error("Background sync task failed", exc_info=exc)

    async def _execute_guarded(self, companies: list[CompanyConfig]) -> list[FetchRunRead]:
        """Run fetch + enrich while holding the single-flight guard, always releasing it."""
        try:
            enabled = [c for c in companies if c.enabled]
            await self._events.publish(
                {"type": "run_started", "companies": [c.id for c in enabled]}
            )
            results: list[FetchRunRead] = []

            for company in enabled:
                started_at = datetime.now(UTC)
                await self._events.publish(
                    {"type": "company_started", "company_id": company.id}
                )
                try:
                    fetcher = get_fetcher(
                        company.fetcher_type,
                        browser_backend=self._browser_backend,
                    )
                    outcome = await fetcher.fetch(company)
                except Exception as exc:
                    logger.exception("Fetcher failed for company %s", company.id)
                    outcome = FetchOutcome(error=str(exc))

                run_record = await self._repo.sync_fetch_outcome(
                    company_id=company.id,
                    outcome=outcome,
                    started_at=started_at,
                    anomaly_drop_threshold=self._settings.anomaly_drop_threshold,
                    anomaly_min_active_jobs=self._settings.anomaly_min_active_jobs,
                    expiration_missed_runs=self._settings.expiration_missed_runs,
                )
                results.append(run_record)
                await self._events.publish(
                    {
                        "type": "company_finished",
                        "company_id": company.id,
                        "status": run_record.status.value,
                        "jobs_found": run_record.jobs_found,
                        "new_jobs": run_record.new_jobs,
                    }
                )

            enriched_count = await self._enrichment.run()
            await self._events.publish(
                {"type": "enrichment_finished", "enriched_count": enriched_count}
            )
            await self._events.publish(
                {"type": "run_finished", "runs": len(results)}
            )
            return results
        finally:
            self._running = False

    async def run_once(self, companies: list[CompanyConfig]) -> list[FetchRunRead]:
        """Run a full fetch + enrich cycle; raises AlreadyRunningError if already running."""
        self._acquire_guard()
        return await self._execute_guarded(companies)

    def start_background(
        self, companies: list[CompanyConfig]
    ) -> asyncio.Task[list[FetchRunRead]]:
        """Atomically acquire the guard and schedule a tracked background fetch + enrich task."""
        self._acquire_guard()
        task = asyncio.create_task(self._execute_guarded(companies))
        self._background_task = task
        task.add_done_callback(self._on_background_task_done)
        return task

    async def shutdown(self) -> None:
        """Cancel and cleanly await any active background sync task."""
        task = self._background_task
        if task is None:
            return
        if not task.done():
            task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception("Background sync task raised during shutdown")
        finally:
            if self._background_task is task:
                self._background_task = None
