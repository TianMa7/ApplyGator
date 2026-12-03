"""Offline unit tests for AshbyFetcher."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from urllib.parse import urlparse

from applygator.core.config import CompanyConfig
from applygator.core.http import HttpClient
from applygator.fetchers.ats.ashby import AshbyFetcher
from applygator.fetchers.registry import get_fetcher, list_fetchers

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures" / "ashby"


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


def test_ashby_fetcher_registered() -> None:
    assert "ashby" in list_fetchers()
    fetcher = get_fetcher("ashby")
    assert isinstance(fetcher, AshbyFetcher)


async def test_ashby_fetch_parses_fixture_and_invariants() -> None:
    payload = _load_fixture("jobs.json")
    mock_client = AsyncMock(spec=HttpClient)
    mock_client.get_json = AsyncMock(return_value=payload)

    company = CompanyConfig(
        id="acme_ashby",
        name="Acme Corp",
        careers_url="https://jobs.ashbyhq.com/acme",
        fetcher_type="ashby",
    )

    fetcher = AshbyFetcher(http_client=mock_client)
    outcome = await fetcher.fetch(company)

    assert outcome.error is None
    assert outcome.stats.pages_fetched == 1
    # Unlisted job in fixture is filtered out (4 total -> 3 listed)
    assert outcome.stats.jobs_found == 3
    assert outcome.stats.duration_ms >= 0
    assert len(outcome.jobs) == 3

    mock_client.get_json.assert_awaited_once_with(
        "https://api.ashbyhq.com/posting-api/job-board/acme?includeCompensation=true"
    )
    _assert_schema_invariants(outcome.jobs)

    # Job 1: workplaceType="Hybrid" beats isRemote=True; annual USD compensation; team separated
    j1 = outcome.jobs[0]
    assert j1.external_job_id == "ashby-job-001"
    assert j1.title == "Staff Infrastructure Engineer"
    assert j1.locations == ["San Francisco, CA", "New York, NY"]
    assert j1.location == "San Francisco, CA; New York, NY"
    assert j1.department == "Engineering"
    assert j1.team == "Cloud Infra"
    assert j1.employment_type == "full_time"
    assert j1.workplace_type == "hybrid"
    assert j1.work_type_hint == "Hybrid"
    assert j1.pay_min == 190000.0
    assert j1.pay_max == 230000.0
    assert j1.pay_currency == "USD"
    assert j1.pay_period == "year"
    assert j1.pay_raw == "$190K – $230K"
    assert j1.posted_date == datetime(2025, 2, 5, 19, 15, 0, tzinfo=UTC)
    assert "alert" not in j1.raw_description
    assert "Own multi-region Kubernetes & observability." in j1.raw_description

    # Job 2: department null, team set, sparse location enriched from postalAddress,
    # workplaceType null -> isRemote=True fallback, pay_raw fallback from scrapeable summary
    j2 = outcome.jobs[1]
    assert j2.external_job_id == "ashby-job-002"
    assert j2.department is None
    assert j2.team == "Web Experience"
    assert j2.locations == ["Austin, TX, United States"]
    assert j2.location == "Austin, TX, United States"
    assert j2.employment_type == "full_time"
    assert j2.workplace_type == "remote"
    assert j2.work_type_hint == "Remote"
    assert j2.pay_min is None
    assert j2.pay_max is None
    assert j2.pay_currency is None
    assert j2.pay_period is None
    assert j2.pay_raw == "$140K – $170K + equity"
    assert j2.posted_date == datetime(2025, 2, 10, 0, 0, 0, tzinfo=UTC)
    assert j2.raw_description == "Build fast TypeScript & React dashboards."

    # Job 3: hourly CAD intern compensation from compensationTiers, OnSite -> onsite
    j3 = outcome.jobs[2]
    assert j3.external_job_id is None
    assert j3.canonical_url == "https://jobs.ashbyhq.com/acme/research-scientist-intern"
    assert j3.locations == ["Toronto, ON", "Montreal, QC"]
    assert j3.location == "Toronto, ON; Montreal, QC"
    assert j3.department == "Research"
    assert j3.team == "Foundation Models"
    assert j3.employment_type == "intern"
    assert j3.workplace_type == "onsite"
    assert j3.work_type_hint == "OnSite"
    assert j3.pay_min == 55.0
    assert j3.pay_max == 65.0
    assert j3.pay_currency == "CAD"
    assert j3.pay_period == "hour"
    assert j3.pay_raw == "CA$55 – CA$65 / hr"
    assert j3.posted_date is None
    assert j3.raw_description == "Explore novel training algorithms."


async def test_ashby_config_override_and_error_handling() -> None:
    mock_client = AsyncMock(spec=HttpClient)
    mock_client.get_json = AsyncMock(return_value={"jobs": []})
    fetcher = AshbyFetcher(http_client=mock_client)

    company = CompanyConfig(
        id="custom_ashby",
        name="Custom Co",
        careers_url="https://custom.example.com/careers",
        fetcher_type="ashby",
        config={"job_board_name": "custom-board"},
    )
    outcome = await fetcher.fetch(company)
    assert outcome.error is None
    mock_client.get_json.assert_awaited_once_with(
        "https://api.ashbyhq.com/posting-api/job-board/custom-board?includeCompensation=true"
    )

    missing = CompanyConfig(
        id="no_board",
        name="No Board",
        careers_url="https://example.com/careers",
        fetcher_type="ashby",
    )
    err_missing = await fetcher.fetch(missing)
    assert err_missing.error is not None
    assert err_missing.jobs == []

    mock_client.get_json = AsyncMock(return_value={"unexpected": True})
    err_shape = await fetcher.fetch(company)
    assert err_shape.error is not None
    assert "missing 'jobs' list" in err_shape.error
    assert err_shape.jobs == []
