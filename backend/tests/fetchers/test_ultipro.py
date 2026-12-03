"""Offline unit tests for UltiProFetcher."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from urllib.parse import urlparse

from applygator.core.config import CompanyConfig
from applygator.core.http import HttpClient
from applygator.fetchers.ats.ultipro import UltiProFetcher
from applygator.fetchers.registry import get_fetcher, list_fetchers

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures" / "ultipro"
BOARD_UUID = "99999999-8888-7777-6666-555555555555"


def _load_json(name: str) -> Any:
    return json.loads((FIXTURES_DIR / name).read_text(encoding="utf-8"))


def _load_text(name: str) -> str:
    return (FIXTURES_DIR / name).read_text(encoding="utf-8")


def _assert_schema_invariants(jobs: list[Any]) -> None:
    keys: set[str] = set()
    for job in jobs:
        assert job.title.strip() != ""
        parsed = urlparse(job.canonical_url)
        assert parsed.scheme in {"http", "https"}
        assert parsed.netloc != ""
        assert "utm_" not in parsed.query
        key = job.external_job_id or job.canonical_url
        assert key not in keys, f"Duplicate job key: {key}"
        keys.add(key)
        if job.posted_date is not None:
            assert job.posted_date.tzinfo == UTC


def test_ultipro_fetcher_registered() -> None:
    assert "ultipro" in list_fetchers()
    fetcher = get_fetcher("ultipro")
    assert isinstance(fetcher, UltiProFetcher)


async def test_ultipro_pagination_detail_fetch_and_invariants() -> None:
    page1 = _load_json("search_page1.json")
    page2 = _load_json("search_page2.json")
    detail_html = _load_text("detail_opp1.html")

    mock_client = AsyncMock(spec=HttpClient)
    mock_client.post_json = AsyncMock(side_effect=[page1, page2])

    async def _fake_get_text(url: str) -> str:
        if "11111111-aaaa-4bbb-8ccc-000000000001" in url:
            return detail_html
        if "22222222-aaaa-4bbb-8ccc-000000000002" in url:
            raise RuntimeError("transient 503 on detail page")
        return ""

    mock_client.get_text = AsyncMock(side_effect=_fake_get_text)

    company = CompanyConfig(
        id="acme_ca",
        name="Acme Canada",
        careers_url=(
            f"https://recruiting.ultipro.ca/ACM1001ACME/JobBoard/{BOARD_UUID}/?q=&o=postedDateDesc"
        ),
        fetcher_type="ultipro",
        config={"page_size": 2, "fetch_details": True},
    )

    fetcher = UltiProFetcher(http_client=mock_client)
    outcome = await fetcher.fetch(company)

    assert outcome.error is None
    assert outcome.stats.pages_fetched == 2
    assert outcome.stats.jobs_found == 3
    assert outcome.stats.duration_ms >= 0
    assert len(outcome.jobs) == 3

    expected_search_url = (
        f"https://recruiting.ultipro.ca/ACM1001ACME/JobBoard/{BOARD_UUID}/JobBoardView/LoadSearchResults"
    )
    assert mock_client.post_json.await_count == 2
    first_call = mock_client.post_json.await_args_list[0].args
    second_call = mock_client.post_json.await_args_list[1].args
    assert first_call[0] == expected_search_url
    assert first_call[1]["opportunitySearch"]["Top"] == 2
    assert first_call[1]["opportunitySearch"]["Skip"] == 0
    assert second_call[1]["opportunitySearch"]["Top"] == 2
    assert second_call[1]["opportunitySearch"]["Skip"] == 2

    _assert_schema_invariants(outcome.jobs)

    # Job 1: detail HTML extracted cleanly, multi-location deduped, -05:00 -> UTC,
    # CandidateOpportunityDetail enriches WorkType and Compensation
    j1 = outcome.jobs[0]
    assert j1.external_job_id == "11111111-aaaa-4bbb-8ccc-000000000001"
    assert (
        j1.canonical_url
        == f"https://recruiting.ultipro.ca/ACM1001ACME/JobBoard/{BOARD_UUID}/OpportunityDetail?opportunityId=11111111-aaaa-4bbb-8ccc-000000000001"
    )
    assert j1.title == "Senior Platform Engineer & Architect"
    assert j1.locations == ["Toronto, ON, CAN", "Ottawa, ON, CAN"]
    assert j1.location == "Toronto, ON, CAN; Ottawa, ON, CAN"
    assert j1.department == "Engineering"
    assert j1.employment_type == "full_time"
    assert j1.workplace_type == "onsite"
    assert j1.work_type_hint == "On-site"
    assert j1.pay_min == 145000.0
    assert j1.pay_max == 175000.0
    assert j1.pay_currency == "CAD"
    assert j1.pay_period == "year"
    assert j1.pay_raw == "CA$145,000 - CA$175,000 / year"
    assert j1.posted_date == datetime(2025, 2, 18, 16, 30, 0, tzinfo=UTC)
    assert "Design resilient distributed services & cloud infrastructure." in j1.raw_description
    assert "Python & Kubernetes" in j1.raw_description
    assert "__TRACKING__" not in j1.raw_description
    assert "Navigation Links" not in j1.raw_description
    assert "on\n:" not in j1.raw_description
    assert "#" not in j1.raw_description

    # Job 2: detail fetch failed -> gracefully fell back to BriefDescription, IsRemote=True
    j2 = outcome.jobs[1]
    assert j2.workplace_type == "remote"
    assert j2.work_type_hint == "Remote"
    assert j2.employment_type == "full_time"
    assert j2.department == "Data Science"
    assert j2.pay_min is None
    assert j2.posted_date == datetime(2025, 2, 20, 0, 0, 0, tzinfo=UTC)
    assert "applied ML" in j2.raw_description
    assert "evaluation pipelines." in j2.raw_description
    assert "<strong>" not in j2.raw_description

    # Job 3: page 2, nullable date, Part-time, Hybrid work type, LocalizedDescription fallback
    j3 = outcome.jobs[2]
    assert j3.locations == ["Montreal Office"]
    assert j3.department == "Quality Assurance"
    assert j3.employment_type == "part_time"
    assert j3.workplace_type == "hybrid"
    assert j3.work_type_hint == "Hybrid"
    assert j3.posted_date is None
    assert j3.raw_description == "Maintain automated regression suites & CI pipelines."


async def test_ultipro_numbered_host_config_override_and_skip_details() -> None:
    page2 = _load_json("search_page2.json")
    mock_client = AsyncMock(spec=HttpClient)
    mock_client.post_json = AsyncMock(return_value=page2)
    mock_client.get_text = AsyncMock()

    company = CompanyConfig(
        id="acme_us2",
        name="Acme US",
        careers_url="https://careers.example.com/jobs",
        fetcher_type="ultipro",
        config={
            "host": "recruiting2.ultipro.com",
            "tenant": "ACM2002US",
            "board_id": BOARD_UUID,
            "fetch_details": False,
        },
    )

    fetcher = UltiProFetcher(http_client=mock_client)
    outcome = await fetcher.fetch(company)

    assert outcome.error is None
    assert outcome.stats.pages_fetched == 1
    assert outcome.stats.jobs_found == 1
    mock_client.get_text.assert_not_awaited()
    assert (
        outcome.jobs[0].canonical_url
        == f"https://recruiting2.ultipro.com/ACM2002US/JobBoard/{BOARD_UUID}/OpportunityDetail?opportunityId=33333333-aaaa-4bbb-8ccc-000000000003"
    )


async def test_ultipro_error_handling() -> None:
    mock_client = AsyncMock(spec=HttpClient)
    fetcher = UltiProFetcher(http_client=mock_client)

    missing = CompanyConfig(
        id="no_board",
        name="No Board",
        careers_url="https://example.com/careers",
        fetcher_type="ultipro",
    )
    err_missing = await fetcher.fetch(missing)
    assert err_missing.error is not None
    assert err_missing.jobs == []

    mock_client.post_json = AsyncMock(return_value={"unexpected": True})
    valid_company = CompanyConfig(
        id="bad_shape",
        name="Bad Shape",
        careers_url=f"https://recruiting.ultipro.com/TEN1/JobBoard/{BOARD_UUID}/",
        fetcher_type="ultipro",
    )
    err_shape = await fetcher.fetch(valid_company)
    assert err_shape.error is not None
    assert "missing 'opportunities' list" in err_shape.error
    assert err_shape.jobs == []


async def test_ultipro_missing_or_malformed_script_falls_back_to_brief_description() -> None:
    page2 = _load_json("search_page2.json")
    knockout_shell_only = """<!doctype html>
<html><body>
  <main><div data-automation="job-description">on : : : #: : . :</div></main>
  <script>new US.Opportunity.CandidateOpportunityDetail({invalid json</script>
</body></html>"""

    mock_client = AsyncMock(spec=HttpClient)
    mock_client.post_json = AsyncMock(return_value=page2)
    mock_client.get_text = AsyncMock(return_value=knockout_shell_only)

    company = CompanyConfig(
        id="acme_fallback",
        name="Acme Fallback",
        careers_url=f"https://recruiting.ultipro.ca/ACM1/JobBoard/{BOARD_UUID}/",
        fetcher_type="ultipro",
        config={"fetch_details": True},
    )

    fetcher = UltiProFetcher(http_client=mock_client)
    outcome = await fetcher.fetch(company)

    assert outcome.error is None
    assert len(outcome.jobs) == 1
    assert outcome.jobs[0].raw_description == "Maintain automated regression suites & CI pipelines."
    assert "#:" not in outcome.jobs[0].raw_description
