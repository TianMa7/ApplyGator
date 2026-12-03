"""Offline unit tests for GreenhouseFetcher."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from urllib.parse import urlparse

from applygator.core.config import CompanyConfig
from applygator.core.http import HttpClient
from applygator.fetchers.ats.greenhouse import GreenhouseFetcher
from applygator.fetchers.registry import get_fetcher, list_fetchers

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures" / "greenhouse"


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


def test_greenhouse_fetcher_registered() -> None:
    assert "greenhouse" in list_fetchers()
    fetcher = get_fetcher("greenhouse")
    assert isinstance(fetcher, GreenhouseFetcher)


async def test_greenhouse_fetch_parses_fixture_and_invariants() -> None:
    payload = _load_fixture("jobs.json")
    mock_client = AsyncMock(spec=HttpClient)
    mock_client.get_json = AsyncMock(return_value=payload)

    company = CompanyConfig(
        id="acme_gh",
        name="Acme Corp",
        careers_url="https://boards.greenhouse.io/acme",
        fetcher_type="greenhouse",
        config={"board_token": "acme"},
    )

    fetcher = GreenhouseFetcher(http_client=mock_client)
    outcome = await fetcher.fetch(company)

    assert outcome.error is None
    assert outcome.stats.pages_fetched == 1
    assert outcome.stats.jobs_found == 3
    assert outcome.stats.duration_ms >= 0
    assert len(outcome.jobs) == 3

    # Default fetch_pay_transparency=False -> only 1 list request
    mock_client.get_json.assert_awaited_once_with(
        "https://boards-api.greenhouse.io/v1/boards/acme/jobs?content=true"
    )
    _assert_schema_invariants(outcome.jobs)

    # Job 1: entity-encoded HTML, multi-location, offset timestamp -> UTC, metadata hints
    j1 = outcome.jobs[0]
    assert j1.external_job_id == "4012345001"
    assert j1.title == "Senior Backend Engineer & Distributed Systems"
    assert j1.locations == ["San Francisco, CA", "New York, NY"]
    assert j1.location == "San Francisco, CA; New York, NY"
    assert j1.department == "Core Engineering"
    assert j1.employment_type == "full_time"
    assert j1.workplace_type == "hybrid"
    assert j1.work_type_hint == "Hybrid"
    assert j1.pay_min is None
    assert j1.pay_max is None
    assert j1.posted_date == datetime(2025, 1, 20, 14, 0, 0, tzinfo=UTC)
    assert "&lt;" not in j1.raw_description
    assert "<div" not in j1.raw_description
    assert "Build scalable Python & SQLite pipelines." in j1.raw_description

    # Job 2: first_published null -> falls back to updated_at, multiple departments
    j2 = outcome.jobs[1]
    assert j2.external_job_id == "4012345002"
    assert j2.locations == ["Remote - US"]
    assert j2.location == "Remote - US"
    assert j2.department == "Developer Experience, Platform"
    assert j2.employment_type == "intern"
    assert j2.workplace_type == "remote"
    assert j2.work_type_hint == "Remote"
    assert j2.posted_date == datetime(2025, 2, 14, 18, 45, 0, tzinfo=UTC)

    # Job 3: nullable id and dates, locations populated from offices
    j3 = outcome.jobs[2]
    assert j3.external_job_id is None
    assert j3.canonical_url == "https://boards.greenhouse.io/acme/jobs/product-designer-open"
    assert j3.locations == ["Seattle, WA", "Austin, TX"]
    assert j3.location == "Seattle, WA; Austin, TX"
    assert j3.department == "Design"
    assert j3.employment_type is None
    assert j3.workplace_type is None
    assert j3.work_type_hint is None
    assert j3.posted_date is None


async def test_greenhouse_pay_transparency_opt_in_and_graceful_fallback() -> None:
    payload = _load_fixture("jobs.json")
    detail_401 = _load_fixture("job_detail_4012345001.json")

    async def _fake_get_json(url: str) -> Any:
        if url == "https://boards-api.greenhouse.io/v1/boards/acme/jobs?content=true":
            return payload
        if url == "https://boards-api.greenhouse.io/v1/boards/acme/jobs/4012345001?pay_transparency=true":
            return detail_401
        if url == "https://boards-api.greenhouse.io/v1/boards/acme/jobs/4012345002?pay_transparency=true":
            raise RuntimeError("HTTP 502 transient error")
        raise AssertionError(f"Unexpected URL: {url}")

    mock_client = AsyncMock(spec=HttpClient)
    mock_client.get_json = AsyncMock(side_effect=_fake_get_json)

    company = CompanyConfig(
        id="acme_gh_pay",
        name="Acme Corp",
        careers_url="https://boards.greenhouse.io/acme",
        fetcher_type="greenhouse",
        config={"board_token": "acme", "fetch_pay_transparency": True},
    )

    fetcher = GreenhouseFetcher(http_client=mock_client)
    outcome = await fetcher.fetch(company)

    assert outcome.error is None
    assert len(outcome.jobs) == 3

    # Job 1: pay_input_ranges parsed cleanly (cents -> dollars)
    j1 = outcome.jobs[0]
    assert j1.pay_min == 165000.0
    assert j1.pay_max == 210000.0
    assert j1.pay_currency == "USD"
    assert j1.pay_period == "year"
    assert j1.pay_raw == "$165,000 - $210,000 USD annually"

    # Job 2: detail request failed -> degraded gracefully with None pay fields
    j2 = outcome.jobs[1]
    assert j2.pay_min is None
    assert j2.pay_max is None
    assert j2.pay_currency is None
    assert j2.pay_period is None

    # Job 3: no external_job_id -> skipped detail fetch cleanly
    j3 = outcome.jobs[2]
    assert j3.pay_min is None


async def test_greenhouse_pay_transparency_respects_semaphore_limit() -> None:
    jobs_list = [
        {
            "id": 1000 + idx,
            "title": f"Engineer {idx}",
            "absolute_url": f"https://boards.greenhouse.io/acme/jobs/{1000 + idx}",
            "location": {"name": "Remote"},
            "departments": [{"id": 1, "name": "Engineering"}],
            "offices": [],
            "metadata": [],
        }
        for idx in range(12)
    ]

    active = 0
    max_active = 0

    async def _slow_get_json(url: str) -> Any:
        nonlocal active, max_active
        if url.endswith("/jobs?content=true"):
            return {"jobs": jobs_list}
        active += 1
        max_active = max(max_active, active)
        await asyncio.sleep(0.01)
        active -= 1
        return {
            "pay_input_ranges": [
                {"min_cents": 10000000, "max_cents": 12000000, "currency_type": "USD"}
            ]
        }

    mock_client = AsyncMock(spec=HttpClient)
    mock_client.get_json = AsyncMock(side_effect=_slow_get_json)

    company = CompanyConfig(
        id="acme_gh_sem",
        name="Acme Sem",
        careers_url="https://boards.greenhouse.io/acme",
        fetcher_type="greenhouse",
        config={"board_token": "acme", "fetch_pay_transparency": True},
    )

    fetcher = GreenhouseFetcher(http_client=mock_client)
    outcome = await fetcher.fetch(company)

    assert outcome.error is None
    assert len(outcome.jobs) == 12
    assert 1 < max_active <= 5
    assert all(j.pay_min == 100000.0 and j.pay_max == 120000.0 for j in outcome.jobs)


async def test_greenhouse_resolves_token_from_careers_url_and_embed_url() -> None:
    mock_client = AsyncMock(spec=HttpClient)
    mock_client.get_json = AsyncMock(return_value={"jobs": []})
    fetcher = GreenhouseFetcher(http_client=mock_client)

    company = CompanyConfig(
        id="embed_co",
        name="Embed Co",
        careers_url="https://boards.greenhouse.io/embed/job_board?for=embedco",
        fetcher_type="greenhouse",
    )
    outcome = await fetcher.fetch(company)
    assert outcome.error is None
    mock_client.get_json.assert_awaited_once_with(
        "https://boards-api.greenhouse.io/v1/boards/embedco/jobs?content=true"
    )


async def test_greenhouse_returns_error_on_missing_token_or_http_failure() -> None:
    mock_client = AsyncMock(spec=HttpClient)
    fetcher = GreenhouseFetcher(http_client=mock_client)

    missing = CompanyConfig(
        id="bad_co",
        name="Bad Co",
        careers_url="https://example.com/careers",
        fetcher_type="greenhouse",
    )
    outcome_missing = await fetcher.fetch(missing)
    assert outcome_missing.error is not None
    assert outcome_missing.jobs == []
    assert outcome_missing.stats.pages_fetched == 0

    mock_client.get_json = AsyncMock(side_effect=RuntimeError("HTTP 503"))
    valid = CompanyConfig(
        id="acme_gh",
        name="Acme Corp",
        careers_url="https://job-boards.greenhouse.io/acme",
        fetcher_type="greenhouse",
    )
    outcome_http = await fetcher.fetch(valid)
    assert outcome_http.error is not None
    assert "HTTP 503" in outcome_http.error
    assert outcome_http.jobs == []
