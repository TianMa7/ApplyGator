"""Two-stage enrichment pipeline: deterministic rules first, then batched AI."""

from __future__ import annotations

import asyncio
import logging

from applygator.core.schemas import (
    EnrichedFields,
    EnrichmentStatus,
    JobDetail,
    PositionType,
    WorkType,
)
from applygator.core.storage import StorageRepository
from applygator.enricher.ai import AIEnricher
from applygator.enricher.rules import extract_deterministic

logger = logging.getLogger(__name__)


def _needs_ai(fields: EnrichedFields) -> bool:
    return (
        fields.role is None
        or fields.position_type in (None, PositionType.UNKNOWN)
        or fields.work_type in (None, WorkType.UNKNOWN)
    )


class EnrichmentPipeline:
    """Pulls pending/retryable jobs and applies deterministic rules + optional AI enrichment."""

    def __init__(
        self,
        repository: StorageRepository,
        ai_enricher: AIEnricher,
        batch_size: int = 20,
    ) -> None:
        self._repo = repository
        self._ai = ai_enricher
        self._batch_size = batch_size

    async def run(self) -> int:
        """Process pending and previously failed enrichment jobs and return count updated."""
        processed = 0
        while True:
            batch = await self._repo.get_retryable_enrichment_jobs(limit=self._batch_size)
            if not batch:
                break

            partial: dict[int, EnrichedFields] = {}
            needs_ai_jobs: list[JobDetail] = []

            for job in batch:
                fields = await asyncio.to_thread(
                    extract_deterministic,
                    job.title,
                    job.raw_description,
                    job.location,
                )
                partial[job.id] = fields
                if _needs_ai(fields):
                    needs_ai_jobs.append(job)

            ai_failed = False
            if needs_ai_jobs and self._ai.is_enabled:
                try:
                    updated = await self._ai.enrich_batch(needs_ai_jobs, partial)
                    partial.update(updated)
                except Exception:
                    logger.exception(
                        "AI enrichment batch failed; persisting deterministic fields "
                        "and keeping %d ambiguous job(s) retryable",
                        len(needs_ai_jobs),
                    )
                    ai_failed = True

            needs_ai_ids = {job.id for job in needs_ai_jobs}
            for job in batch:
                status = (
                    EnrichmentStatus.FAILED
                    if ai_failed and job.id in needs_ai_ids
                    else EnrichmentStatus.DONE
                )
                await self._repo.apply_enrichment(job.id, partial[job.id], status)
                processed += 1

            if ai_failed or len(batch) < self._batch_size:
                break

        return processed
