"""Offline unit tests for LeverFetcher."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from urllib.parse import urlparse

from applygator.core.config import CompanyConfig
from applygator.core.http import HttpClient
from applygator.fetchers.ats.lever import LeverFetcher
from applygator.fetchers.registry import get_fetcher, list_fetchers

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures" / "lever"


def _load_fixture(name: str) -> Any:
    return json.loads((FIXTURES_DIR / name).read_text(encoding="utf-8"))


def _assert_schema_invariants(jobs: list[Any]) -> None:
    keys: set[str] = set()
    for job in jobs:
        assert job.title.strip() != ""
        parsed = urlparse(job.canonical_url)
        assert parsed.scheme in {"http", "https"}
        assert parsed.netloc != ""
        key = job.external_job_id or job.canonical_url
        assert key not in keys, f"Duplicate job key: {key}"
        keys.add(key)
        if job.posted_date is not None:
            assert job.posted_date.tzinfo == UTC


def test_lever_fetcher_registered() -> None:
    assert "lever" in list_fetchers()
    fetcher = get_fetcher("lever")
    assert isinstance(fetcher, LeverFetcher)


async def test_lever_fetch_paginates_fixtures_and_invariants() -> None:
    page1 = _load_fixture("postings_page1.json")
    page2 = _load_fixture("postings_page2.json")

    mock_client = AsyncMock(spec=HttpClient)
    mock_client.get_json = AsyncMock(side_effect=[page1, page2])

    company = CompanyConfig(
        id="acme_lever",
        name="Acme Corp",
        careers_url="https://jobs.lever.co/acme",
        fetcher_type="lever",
        config={"page_size": 2},
    )

    fetcher = LeverFetcher(http_client=mock_client)
    outcome = await fetcher.fetch(company)

    assert outcome.error is None
    assert outcome.stats.pages_fetched == 2
    assert outcome.stats.jobs_found == 3
    assert outcome.stats.duration_ms >= 0
    assert len(outcome.jobs) == 3

    calls = [call.args[0] for call in mock_client.get_json.await_args_list]
    assert calls == [
        "https://api.lever.co/v0/postings/acme?mode=json&limit=2&skip=0",
        "https://api.lever.co/v0/postings/acme?mode=json&limit=2&skip=2",
    ]
    _assert_schema_invariants(outcome.jobs)

    # Job 1: multi-location, HTML + lists + additional, ms epoch -> UTC
    j1 = outcome.jobs[0]
    assert j1.external_job_id == "a1b2c3d4-0001-4000-8000-000000000001"
    assert j1.title == "Machine Learning Engineer"
    assert j1.locations == ["New York, NY", "San Francisco, CA", "Seattle, WA"]
    assert j1.location == "New York, NY; San Francisco, CA; Seattle, WA"
    assert j1.department == "Applied AI"
    assert j1.employment_type == "Full-time"
    assert j1.work_type_hint == "hybrid"
    assert j1.posted_date == datetime.fromtimestamp(1737381600, tz=UTC)
    assert "<div" not in j1.raw_description
    assert "Design & deploy production ML ranking models." in j1.raw_description
    assert "What you will do" in j1.raw_description
    assert "Train neural retrieval models" in j1.raw_description
    assert "Competitive equity & benefits." in j1.raw_description

    # Job 2: department null -> falls back to team, plain description fallback
    j2 = outcome.jobs[1]
    assert j2.external_job_id == "a1b2c3d4-0002-4000-8000-000000000002"
    assert j2.department == "Data Platform"
    assert j2.employment_type == "Internship"
    assert j2.work_type_hint == "remote"
    assert j2.raw_description == "Work on streaming ingestion pipelines."

    # Job 3 (page 2): nullable id & date, workplaceType "unspecified" -> None
    j3 = outcome.jobs[2]
    assert j3.external_job_id is None
    assert j3.canonical_url == "https://jobs.lever.co/acme/tpm-open-role"
    assert j3.locations == ["Austin, TX"]
    assert j3.location == "Austin, TX"
    assert j3.department == "Operations"
    assert j3.employment_type == "Contract"
    assert j3.work_type_hint is None
    assert j3.posted_date is None


async def test_lever_supports_eu_region_and_handles_errors() -> None:
    mock_client = AsyncMock(spec=HttpClient)
    mock_client.get_json = AsyncMock(return_value=[])
    fetcher = LeverFetcher(http_client=mock_client)

    eu_company = CompanyConfig(
        id="eu_co",
        name="EU Corp",
        careers_url="https://jobs.eu.lever.co/eucorp",
        fetcher_type="lever",
    )
    outcome = await fetcher.fetch(eu_company)
    assert outcome.error is None
    assert outcome.stats.pages_fetched == 1
    assert outcome.stats.jobs_found == 0
    mock_client.get_json.assert_awaited_once_with(
        "https://api.eu.lever.co/v0/postings/eucorp?mode=json&limit=100&skip=0"
    )

    mock_client.get_json = AsyncMock(side_effect=RuntimeError("HTTP 500"))
    err_outcome = await fetcher.fetch(eu_company)
    assert err_outcome.error is not None
    assert "HTTP 500" in err_outcome.error
    assert err_outcome.jobs == []
