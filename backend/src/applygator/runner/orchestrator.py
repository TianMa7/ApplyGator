"""Single-flight sync orchestrator coordinating fetchers, storage, and enrichment."""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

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
        companies_provider: Callable[[], list[CompanyConfig]] | None = None,
    ) -> None:
        self._repo = repository
        self._enrichment = enrichment
        self._settings = settings
        self._events = event_bus or EventBus()
        self._browser_backend = browser_backend
        self._companies_provider = companies_provider
        self._running = False
        self._shutting_down = False
        self._background_task: asyncio.Task[list[FetchRunRead]] | None = None
        self._scheduled_queue: deque[str] = deque()
        self._scheduled_queued_ids: set[str] = set()
        self._scheduled_providers: dict[str, Callable[[], list[CompanyConfig]]] = {}
        self._drain_task: asyncio.Task[None] | None = None

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def background_task(self) -> asyncio.Task[list[FetchRunRead]] | None:
        """Return the currently tracked background sync task, if any."""
        return self._background_task

    @property
    def drain_task(self) -> asyncio.Task[None] | None:
        """Return the currently active scheduled-queue drain task, if any."""
        return self._drain_task

    @property
    def pending_scheduled_ids(self) -> tuple[str, ...]:
        """Return the deduplicated FIFO snapshot of queued scheduled company IDs."""
        return tuple(self._scheduled_queue)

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

    def _on_drain_task_done(self, task: asyncio.Task[None]) -> None:
        if self._drain_task is task:
            self._drain_task = None
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error("Scheduled sync drain task failed", exc_info=exc)

    def _maybe_start_drain_task(self) -> None:
        """Start draining the scheduled queue if idle and not shutting down."""
        if self._shutting_down or self._running or not self._scheduled_queue:
            return
        if self._drain_task is not None and not self._drain_task.done():
            return
        task = asyncio.create_task(self._drain_scheduled_queue())
        self._drain_task = task
        task.add_done_callback(self._on_drain_task_done)

    async def _execute_sync_body(
        self,
        companies: list[CompanyConfig],
        *,
        company_ids: list[str] | None = None,
    ) -> list[FetchRunRead]:
        """Run fetch -> store -> enrich -> SSE events for target enabled companies."""
        enabled = [c for c in companies if c.enabled]
        if company_ids is not None:
            target_ids = set(company_ids)
            enabled = [c for c in enabled if c.id in target_ids]

        await self._events.publish(
            {"type": "run_started", "companies": [c.id for c in enabled]}
        )
        results: list[FetchRunRead] = []
        run_error: str | None = None

        try:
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

                try:
                    run_record = await self._repo.sync_fetch_outcome(
                        company_id=company.id,
                        outcome=outcome,
                        started_at=started_at,
                        anomaly_drop_threshold=self._settings.anomaly_drop_threshold,
                        anomaly_min_active_jobs=self._settings.anomaly_min_active_jobs,
                        expiration_missed_runs=self._settings.expiration_missed_runs,
                    )
                except Exception as exc:
                    logger.exception("Storage sync failed for company %s", company.id)
                    await self._events.publish(
                        {
                            "type": "company_finished",
                            "company_id": company.id,
                            "status": "failed",
                            "jobs_found": 0,
                            "new_jobs": 0,
                            "error": str(exc),
                        }
                    )
                    continue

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
            return results
        except Exception as exc:
            run_error = str(exc)
            raise
        finally:
            finished_event: dict[str, Any] = {
                "type": "run_finished",
                "runs": len(results),
            }
            if run_error is not None:
                finished_event["error"] = run_error
            await self._events.publish(finished_event)

    async def _execute_guarded(
        self,
        companies: list[CompanyConfig],
        *,
        company_ids: list[str] | None = None,
    ) -> list[FetchRunRead]:
        """Run fetch + enrich while holding the single-flight guard, always releasing it."""
        try:
            return await self._execute_sync_body(companies, company_ids=company_ids)
        finally:
            self._running = False
            if self._scheduled_queue and not self._shutting_down:
                self._maybe_start_drain_task()

    async def _drain_scheduled_queue(self) -> None:
        """Sequentially drain queued scheduled syncs under the single-flight guard."""
        try:
            while self._scheduled_queue and not self._shutting_down:
                if self._running:
                    return

                company_id = self._scheduled_queue.popleft()
                self._scheduled_queued_ids.discard(company_id)
                provider = (
                    self._scheduled_providers.pop(company_id, None)
                    or self._companies_provider
                )
                if provider is None:
                    logger.error(
                        "Cannot run scheduled sync for %s: no companies_provider configured",
                        company_id,
                    )
                    continue

                self._running = True
                try:
                    companies = provider()
                    await self._execute_sync_body(companies, company_ids=[company_id])
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("Scheduled sync failed for company %s", company_id)
                finally:
                    self._running = False
        finally:
            if self._drain_task is asyncio.current_task():
                self._drain_task = None
            if self._scheduled_queue and not self._running and not self._shutting_down:
                self._maybe_start_drain_task()

    async def run_once(
        self,
        companies: list[CompanyConfig],
        *,
        company_ids: list[str] | None = None,
    ) -> list[FetchRunRead]:
        """Run a full or targeted fetch + enrich cycle; raises AlreadyRunningError if active."""
        self._acquire_guard()
        return await self._execute_guarded(companies, company_ids=company_ids)

    def start_background(
        self,
        companies: list[CompanyConfig],
        *,
        company_ids: list[str] | None = None,
    ) -> asyncio.Task[list[FetchRunRead]]:
        """Atomically acquire the guard and schedule a tracked background fetch + enrich task."""
        self._acquire_guard()
        task = asyncio.create_task(
            self._execute_guarded(companies, company_ids=company_ids)
        )
        self._background_task = task
        task.add_done_callback(self._on_background_task_done)
        return task

    def enqueue_scheduled_sync(
        self,
        company_id: str,
        companies_provider: Callable[[], list[CompanyConfig]] | None = None,
    ) -> bool:
        """Queue a scheduled company sync for sequential single-flight execution.

        Returns True if the company was newly queued, or False if it was already
        queued (deduplicated) or the orchestrator is shutting down.
        """
        if self._shutting_down:
            return False
        provider = companies_provider or self._companies_provider
        if provider is None:
            raise ValueError(
                "companies_provider must be configured on SyncOrchestrator "
                "or passed to enqueue_scheduled_sync."
            )
        if company_id in self._scheduled_queued_ids:
            return False

        self._scheduled_queue.append(company_id)
        self._scheduled_queued_ids.add(company_id)
        if companies_provider is not None:
            self._scheduled_providers[company_id] = companies_provider
        self._maybe_start_drain_task()
        return True

    async def shutdown(self) -> None:
        """Cancel and cleanly await any active manual or scheduled sync tasks."""
        self._shutting_down = True
        self._scheduled_queue.clear()
        self._scheduled_queued_ids.clear()
        self._scheduled_providers.clear()

        tasks: list[asyncio.Task[Any]] = []
        bg_task = self._background_task
        if bg_task is not None:
            tasks.append(bg_task)
        drain_task = self._drain_task
        if drain_task is not None:
            tasks.append(drain_task)

        try:
            for task in tasks:
                if not task.done():
                    task.cancel()
            for task in tasks:
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                except Exception:
                    logger.exception("Background sync task raised during shutdown")
        finally:
            if self._background_task is bg_task:
                self._background_task = None
            if self._drain_task is drain_task:
                self._drain_task = None
            self._shutting_down = False
