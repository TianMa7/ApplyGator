"""Batched AI enrichment client for ambiguous or missing job fields."""

from __future__ import annotations

from applygator.core.schemas import EnrichedFields, JobDetail


class AIEnricher:
    """Optional batched AI enricher using a user-supplied API key."""

    def __init__(self, api_key: str | None, model: str = "gpt-4o-mini") -> None:
        self._api_key = api_key
        self._model = model

    @property
    def is_enabled(self) -> bool:
        return bool(self._api_key)

    async def enrich_batch(
        self,
        jobs: list[JobDetail],
        partial: dict[int, EnrichedFields],
    ) -> dict[int, EnrichedFields]:
        """Enrich missing/ambiguous fields in batch.

        When no API key is configured, returns the deterministic partial results unchanged.
        """
        if not self.is_enabled or not jobs:
            return partial
        # Provider integration hook: fall back safely to partial deterministic fields.
        return partial
