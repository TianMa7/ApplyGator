"""Strict abstract base class for all ATS and custom fetchers."""

from __future__ import annotations

from abc import ABC, abstractmethod

from applygator.core.config import CompanyConfig
from applygator.core.schemas import FetchOutcome


class BaseFetcher(ABC):
    """Pure, stateless fetcher contract.

    Fetchers must never call AI APIs, write to SQLite, or normalize role/duration.
    """

    @abstractmethod
    async def fetch(self, company: CompanyConfig) -> FetchOutcome:
        """Fetch raw job postings for a single configured company."""
