"""Offline unit tests for WorkdayFetcher."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from urllib.parse import urlparse

from applygator.core.config import CompanyConfig
from applygator.core.http import HttpClient
from applygator.fetchers.ats.workday import WorkdayFetcher, parse_workday_posted_on
from applygator.fetchers.registry import get_fetcher, list_fetchers

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures"


def _load_json(name: str) -> Any:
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


def test_workday_fetcher_registered() -> None:
    assert "workday" in list_fetchers()
    fetcher = get_fetcher("workday")
    assert isinstance(fetcher, WorkdayFetcher)


def test_parse_workday_posted_on_relative_labels() -> None:
    anchor = datetime(2025, 4, 15, 12, 30, 0, tzinfo=UTC)

    assert parse_workday_posted_on("Posted Today", now=anchor) == anchor
    assert parse_workday_posted_on("posted yesterday", now=anchor) == anchor - timedelta(days=1)
    assert parse_workday_posted_on("Posted 1 Day Ago", now=anchor) == anchor - timedelta(days=1)
    assert parse_workday_posted_on("Posted 7 Days Ago", now=anchor) == anchor - timedelta(days=7)
    assert parse_workday_posted_on("Posted 30+ Days Ago", now=anchor) is None
    assert parse_workday_posted_on("Recently Posted", now=anchor) is None
    assert parse_workday_posted_on("", now=anchor) is None
    assert parse_workday_posted_on(None, now=anchor) is None


async def test_workday_pagination_details_key_priority_and_graceful_fallback() -> None:
    page1 = _load_json("workday_list_page1.json")
    page2 = _load_json("workday_list_page2.json")
    detail_jr1001 = _load_json("workday_detail.json")

    mock_client = AsyncMock(spec=HttpClient)
    mock_client.post_json = AsyncMock(side_effect=[page1, page2])

    async def _fake_get_json(url: str, **_kwargs: Any) -> Any:
        if url.endswith("/job/Toronto/Senior-Software-Engineer_JR1001"):
            return detail_jr1001
        if url.endswith("/job/Vancouver/Machine-Learning-Engineer_JR1002"):
            raise RuntimeError("transient 503 on detail endpoint")
        return {}

    mock_client.get_json = AsyncMock(side_effect=_fake_get_json)

    company = CompanyConfig(
        id="acme_wd",
        name="Acme Corp",
        careers_url="https://acme.wd5.myworkdayjobs.com/External",
        fetcher_type="workday",
        config={
            "host": "acme.wd5.myworkdayjobs.com",
            "site": "External",
            "fetch_details": True,
            "search_text": "engineer",
            "applied_facets": {"locationCountry": ["ca"]},
        },
    )

    fetcher = WorkdayFetcher(http_client=mock_client)
    outcome = await fetcher.fetch(company)

    assert outcome.error is None
    assert outcome.stats.pages_fetched == 2
    assert outcome.stats.jobs_found == 4
    assert outcome.stats.duration_ms >= 0
    assert len(outcome.jobs) == 4
    _assert_schema_invariants(outcome.jobs)

    # Verify list requests: default tenant derived from host, limit capped at 20, headers set
    expected_list_url = "https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/External/jobs"
    assert mock_client.post_json.await_count == 2

    call0 = mock_client.post_json.await_args_list[0]
    call1 = mock_client.post_json.await_args_list[1]
    assert call0.args[0] == expected_list_url
    assert call0.args[1] == {
        "appliedFacets": {"locationCountry": ["ca"]},
        "limit": 20,
        "offset": 0,
        "searchText": "engineer",
    }
    assert call0.kwargs["headers"] == {
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    assert call1.args[0] == expected_list_url
    assert call1.args[1]["limit"] == 20
    assert call1.args[1]["offset"] == 2

    # Job 1: detail enriched; jobReqId wins over bulletFields[0]; HTML stripped & locations deduped
    j1 = outcome.jobs[0]
    assert j1.external_job_id == "JR-1001-DETAIL"
    assert (
        j1.canonical_url
        == "https://acme.wd5.myworkdayjobs.com/External/job/Toronto/Senior-Software-Engineer_JR1001"
    )
    assert j1.title == "Senior Software Engineer, Platform & Infra"
    assert j1.locations == ["Toronto, ON", "Montreal, QC"]
    assert j1.location == "Toronto, ON; Montreal, QC"
    assert j1.employment_type == "full_time"
    assert j1.workplace_type == "hybrid"
    assert j1.work_type_hint == "Hybrid"
    assert j1.department == "Platform Engineering"
    assert j1.posted_date == datetime(2025, 3, 10, 0, 0, 0, tzinfo=UTC)
    assert "Build resilient distributed systems & APIs." in j1.raw_description
    assert "Python & Go" in j1.raw_description
    assert "<p>" not in j1.raw_description
    assert "__NOISE__" not in j1.raw_description

    # Job 2: detail request failed -> graceful fallback to list metadata & bulletFields[0]
    j2 = outcome.jobs[1]
    assert j2.external_job_id == "JR1002"
    assert (
        j2.canonical_url
        == "https://acme.wd5.myworkdayjobs.com/External/job/Vancouver/Machine-Learning-Engineer_JR1002"
    )
    assert j2.locations == ["Vancouver, BC"]
    assert j2.raw_description == ""
    assert j2.posted_date is not None

    # Job 3: bulletFields[0] key, Remote hint inferred from location, relative date parsed
    j3 = outcome.jobs[2]
    assert j3.external_job_id == "JR1003"
    assert j3.workplace_type == "remote"
    assert j3.work_type_hint == "Remote"
    assert j3.posted_date is not None

    # Job 4: empty bulletFields -> normalized externalPath; no leading slash; 30+ Days Ago -> None
    j4 = outcome.jobs[3]
    assert j4.external_job_id == "/job/Ottawa/Staff-Security-Analyst"
    assert (
        j4.canonical_url
        == "https://acme.wd5.myworkdayjobs.com/External/job/Ottawa/Staff-Security-Analyst/"
    )
    assert j4.posted_date is None


async def test_workday_fetch_details_false_and_explicit_tenant() -> None:
    page1 = _load_json("workday_list_page1.json")
    page2 = _load_json("workday_list_page2.json")

    mock_client = AsyncMock(spec=HttpClient)
    mock_client.post_json = AsyncMock(side_effect=[page1, page2])
    mock_client.get_json = AsyncMock()

    company = CompanyConfig(
        id="acme_meta_only",
        name="Acme Meta Only",
        careers_url="https://acme.wd5.myworkdayjobs.com/Careers",
        fetcher_type="workday",
        config={
            "host": "https://acme.wd5.myworkdayjobs.com/",
            "tenant": "custom_tenant",
            "site": "/Careers/",
            "fetch_details": False,
        },
    )

    fetcher = WorkdayFetcher(http_client=mock_client)
    outcome = await fetcher.fetch(company)

    assert outcome.error is None
    assert outcome.stats.pages_fetched == 2
    assert outcome.stats.jobs_found == 4
    mock_client.get_json.assert_not_awaited()

    first_url = mock_client.post_json.await_args_list[0].args[0]
    assert first_url == "https://acme.wd5.myworkdayjobs.com/wday/cxs/custom_tenant/Careers/jobs"

    _assert_schema_invariants(outcome.jobs)

    # Without details, Job 1 uses bulletFields[0] and list metadata
    assert outcome.jobs[0].external_job_id == "JR1001"
    assert outcome.jobs[0].raw_description == ""
    assert outcome.jobs[0].employment_type is None
    assert outcome.jobs[0].workplace_type is None
    assert outcome.jobs[0].posted_date is not None
    # Job 3 still infers remote workplace_type from location without details
    assert outcome.jobs[2].workplace_type == "remote"
    # Job 4 has "Posted 30+ Days Ago" -> None
    assert outcome.jobs[3].posted_date is None


async def test_workday_max_jobs_truncation_and_limit_cap() -> None:
    page1_postings = [
        {
            "title": f"Engineer {idx}",
            "externalPath": f"/job/Toronto/Engineer_{idx}",
            "locationsText": "Toronto, ON",
            "postedOn": "Posted Today",
            "bulletFields": [f"JR{idx:04d}"],
        }
        for idx in range(20)
    ]
    page2_postings = [
        {
            "title": f"Engineer {idx}",
            "externalPath": f"/job/Toronto/Engineer_{idx}",
            "locationsText": "Toronto, ON",
            "postedOn": "Posted Yesterday",
            "bulletFields": [f"JR{idx:04d}"],
        }
        for idx in range(20, 25)
    ]

    mock_client = AsyncMock(spec=HttpClient)
    mock_client.post_json = AsyncMock(
        side_effect=[
            {"total": 25, "jobPostings": page1_postings},
            {"total": 0, "jobPostings": page2_postings},
        ]
    )
    mock_client.get_json = AsyncMock()

    company = CompanyConfig(
        id="acme_cap",
        name="Acme Cap",
        careers_url="https://acme.wd1.myworkdayjobs.com/External",
        fetcher_type="workday",
        config={
            "host": "acme.wd1.myworkdayjobs.com",
            "site": "External",
            "fetch_details": False,
            "max_jobs": 22,
        },
    )

    fetcher = WorkdayFetcher(http_client=mock_client)
    outcome = await fetcher.fetch(company)

    assert outcome.error is None
    assert outcome.stats.pages_fetched == 2
    assert outcome.stats.jobs_found == 22
    assert len(outcome.jobs) == 22
    assert mock_client.post_json.await_count == 2
    for call in mock_client.post_json.await_args_list:
        assert call.args[1]["limit"] == 20
    assert mock_client.post_json.await_args_list[0].args[1]["offset"] == 0
    assert mock_client.post_json.await_args_list[1].args[1]["offset"] == 20
    _assert_schema_invariants(outcome.jobs)


async def test_workday_detail_fetch_respects_semaphore_concurrency() -> None:
    postings = [
        {
            "title": f"Role {idx}",
            "externalPath": f"/job/Toronto/Role_{idx}",
            "locationsText": "Toronto, ON",
            "postedOn": "Posted Today",
            "bulletFields": [f"REQ{idx}"],
        }
        for idx in range(12)
    ]

    active = 0
    max_active = 0

    async def _slow_detail(url: str, **_kwargs: Any) -> dict[str, Any]:
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        await asyncio.sleep(0.01)
        active -= 1
        req_num = url.rsplit("_", 1)[-1]
        return {
            "jobPostingInfo": {
                "jobReqId": f"REQ-DETAIL-{req_num}",
                "jobDescription": f"<p>Description for role {req_num}</p>",
                "startDate": "2025-03-01",
            }
        }

    mock_client = AsyncMock(spec=HttpClient)
    mock_client.post_json = AsyncMock(return_value={"total": 12, "jobPostings": postings})
    mock_client.get_json = AsyncMock(side_effect=_slow_detail)

    company = CompanyConfig(
        id="acme_sem",
        name="Acme Sem",
        careers_url="https://acme.wd5.myworkdayjobs.com/External",
        fetcher_type="workday",
        config={
            "host": "acme.wd5.myworkdayjobs.com",
            "site": "External",
            "fetch_details": True,
        },
    )

    fetcher = WorkdayFetcher(http_client=mock_client)
    outcome = await fetcher.fetch(company)

    assert outcome.error is None
    assert len(outcome.jobs) == 12
    assert 1 < max_active <= 5


async def test_workday_error_handling() -> None:
    mock_client = AsyncMock(spec=HttpClient)
    fetcher = WorkdayFetcher(http_client=mock_client)

    missing_cfg = CompanyConfig(
        id="missing_wd",
        name="Missing Workday Config",
        careers_url="https://example.com/careers",
        fetcher_type="workday",
        config={"host": "acme.wd5.myworkdayjobs.com"},
    )
    err_missing = await fetcher.fetch(missing_cfg)
    assert err_missing.error is not None
    assert err_missing.jobs == []
    assert err_missing.stats.pages_fetched == 0

    mock_client.post_json = AsyncMock(return_value={"unexpected": True})
    bad_shape = CompanyConfig(
        id="bad_shape",
        name="Bad Shape",
        careers_url="https://acme.wd5.myworkdayjobs.com/External",
        fetcher_type="workday",
        config={"host": "acme.wd5.myworkdayjobs.com", "site": "External"},
    )
    err_shape = await fetcher.fetch(bad_shape)
    assert err_shape.error is not None
    assert "missing 'jobPostings' list" in err_shape.error
    assert err_shape.jobs == []


async def test_workday_fails_when_all_detail_fetches_fail_for_five_or_more_jobs() -> None:
    mock_client = AsyncMock(spec=HttpClient)
    mock_client.post_json = AsyncMock(
        return_value={
            "total": 5,
            "jobPostings": [
                {
                    "title": f"Engineer {i}",
                    "externalPath": f"/job/SF/Engineer-{i}_REQ-{i}",
                    "bulletFields": [f"REQ-{i}"],
                }
                for i in range(5)
            ],
        }
    )
    mock_client.get_json = AsyncMock(side_effect=RuntimeError("503 Service Unavailable"))

    company = CompanyConfig(
        id="wd_all_fail",
        name="Acme Corp",
        careers_url="https://acme.wd5.myworkdayjobs.com/External",
        fetcher_type="workday",
        config={
            "host": "acme.wd5.myworkdayjobs.com",
            "site": "External",
            "fetch_details": True,
        },
    )

    outcome = await WorkdayFetcher(http_client=mock_client).fetch(company)
    assert outcome.error is not None
    assert "All 5 Workday detail fetches failed" in outcome.error
    assert outcome.jobs == []
