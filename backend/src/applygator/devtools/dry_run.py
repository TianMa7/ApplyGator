"""Live dry-run helper that invokes a fetcher without touching SQLite."""

from __future__ import annotations

from applygator.core.config import CompanyConfig
from applygator.core.schemas import FetchOutcome
from applygator.fetchers import get_fetcher


async def run_dry_run(company: CompanyConfig) -> FetchOutcome:
    """Execute the configured fetcher for a single company without persistence."""
    fetcher = get_fetcher(company.fetcher_type)
    return await fetcher.fetch(company)
