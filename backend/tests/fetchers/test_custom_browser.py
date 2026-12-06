"""Offline unit tests for CustomBrowserFetcher."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from applygator.core.browser import BrowserBackend, WaitUntil
from applygator.core.config import CompanyConfig
from applygator.fetchers.custom.browser_listings import CustomBrowserFetcher
from applygator.fetchers.registry import get_fetcher, list_fetchers

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures" / "custom_browser"


class _FakeBrowserBackend(BrowserBackend):
    """Deterministic in-memory BrowserBackend for offline fetcher tests."""

    def __init__(
        self,
        pages: dict[str, str],
        *,
        error: Exception | None = None,
        max_concurrency: int = 2,
    ) -> None:
        super().__init__(max_concurrency=max_concurrency)
        self._pages = pages
        self._error = error
        self.calls: list[dict[str, Any]] = []

    async def _fetch_html_impl(
        self,
        url: str,
        *,
        wait_for_selector: str | None = None,
        timeout_ms: int | None = None,
        wait_until: WaitUntil | None = None,
    ) -> str:
        self.calls.append(
            {
                "url": url,
                "wait_for_selector": wait_for_selector,
                "timeout_ms": timeout_ms,
                "wait_until": wait_until,
            }
        )
        if self._error is not None:
            raise self._error
        if url not in self._pages:
            raise RuntimeError(f"Unexpected URL requested: {url}")
        return self._pages[url]


def _assert_schema_invariants(jobs: list[Any]) -> None:
    seen_keys: set[str] = set()
    for job in jobs:
        assert job.title.strip() != ""
        parsed = urlparse(job.canonical_url)
        assert parsed.scheme in {"http", "https"}
        assert parsed.netloc != ""
        key = job.external_job_id or job.canonical_url
        assert key not in seen_keys, f"Duplicate job key: {key}"
        seen_keys.add(key)
        if job.posted_date is not None:
            assert job.posted_date.tzinfo == UTC


def test_custom_browser_fetcher_registered() -> None:
    assert "custom_browser" in list_fetchers()
    fetcher = get_fetcher("custom_browser")
    assert isinstance(fetcher, CustomBrowserFetcher)


async def test_custom_browser_parses_fixture_and_invariants() -> None:
    careers_html = (FIXTURES_DIR / "careers.html").read_text(encoding="utf-8")
    careers_url = "https://northstar.example/careers/"
    backend = _FakeBrowserBackend({careers_url: careers_html})

    company = CompanyConfig(
        id="northstar_robotics",
        name="Northstar Robotics",
        careers_url=careers_url,
        fetcher_type="custom_browser",
        config={
            "wait_for_selector": ".job-card",
            "timeout_ms": 12_000,
            "wait_until": "networkidle",
        },
    )

    fetcher = CustomBrowserFetcher(browser_backend=backend)
    outcome = await fetcher.fetch(company)

    assert outcome.error is None
    assert outcome.stats.pages_fetched == 1
    assert outcome.stats.jobs_found == 3
    assert outcome.stats.duration_ms >= 0
    assert len(outcome.jobs) == 3

    assert backend.calls == [
        {
            "url": careers_url,
            "wait_for_selector": ".job-card",
            "timeout_ms": 12_000,
            "wait_until": "networkidle",
        }
    ]
    _assert_schema_invariants(outcome.jobs)

    # Job 1: root-relative URL resolved, entities decoded, script stripped, duplicate skipped
    j1 = outcome.jobs[0]
    assert j1.external_job_id == "ns-101"
    assert j1.canonical_url == "https://northstar.example/careers/jobs/ns-101"
    assert j1.title == "Robotics Software Engineer & Perception"
    assert j1.locations == ["San Francisco, CA", "Remote - US"]
    assert j1.location == "San Francisco, CA; Remote - US"
    assert j1.department == "Autonomy"
    assert j1.employment_type == "Full-time"
    assert j1.work_type_hint == "Hybrid"
    assert j1.workplace_type == "hybrid"
    assert j1.posted_date == datetime(2025, 3, 1, 15, 30, 0, tzinfo=UTC)
    assert "window.__tracking" not in j1.raw_description
    assert "<p>" not in j1.raw_description
    assert "Build real-time C++ & Python perception pipelines." in j1.raw_description
    assert "Collaborate with hardware teams on sensor fusion." in j1.raw_description

    # Job 2: relative path resolved against careers_url, pipe-separated locations, date-only time
    j2 = outcome.jobs[1]
    assert j2.external_job_id == "ns-102"
    assert j2.canonical_url == "https://northstar.example/careers/jobs/ns-102"
    assert j2.locations == ["Seattle, WA", "Austin, TX"]
    assert j2.location == "Seattle, WA; Austin, TX"
    assert j2.department == "Infrastructure"
    assert j2.employment_type == "Internship"
    assert j2.work_type_hint == "Onsite"
    assert j2.workplace_type == "onsite"
    assert j2.posted_date == datetime(2025, 3, 10, 0, 0, 0, tzinfo=UTC)
    assert ".hidden" not in j2.raw_description
    assert "Develop telemetry ingestion APIs" in j2.raw_description

    # Job 3: no data-job-id (uses canonical_url as identity), absolute URL preserved
    j3 = outcome.jobs[2]
    assert j3.external_job_id is None
    assert j3.canonical_url == "https://jobs.northstar.example/openings/product-designer"
    assert j3.title == "Senior Product Designer"
    assert j3.locations == ["Remote - US"]
    assert j3.location == "Remote - US"
    assert j3.department == "Design"
    assert j3.work_type_hint == "Remote"
    assert j3.workplace_type == "remote"
    assert j3.posted_date is None


async def test_custom_browser_fetches_detail_pages_when_enabled() -> None:
    careers_url = "https://northstar.example/careers/"
    detail_url = "https://northstar.example/careers/jobs/ns-101"
    listing_html = """
    <section>
      <article class="job-card" data-job-id="ns-101">
        <h2 class="job-title"><a href="/careers/jobs/ns-101">Robotics Software Engineer</a></h2>
        <span class="job-location">San Francisco, CA</span>
      </article>
    </section>
    """
    detail_html = (FIXTURES_DIR / "detail_eng_101.html").read_text(encoding="utf-8")

    backend = _FakeBrowserBackend(
        {
            careers_url: listing_html,
            detail_url: detail_html,
        }
    )
    company = CompanyConfig(
        id="northstar_detail",
        name="Northstar Robotics",
        careers_url=careers_url,
        fetcher_type="custom_browser",
        config={
            "fetch_detail_pages": True,
            "detail_description_selector": ".job-detail-description",
        },
    )

    fetcher = CustomBrowserFetcher(browser_backend=backend)
    outcome = await fetcher.fetch(company)

    assert outcome.error is None
    assert outcome.stats.pages_fetched == 2
    assert outcome.stats.jobs_found == 1
    assert len(outcome.jobs) == 1
    desc = outcome.jobs[0].raw_description
    assert "low-latency LiDAR & camera fusion" in desc
    assert "ROS2" in desc
    assert "console.log" not in desc
    assert "Navigation Bar" not in desc


async def test_custom_browser_detail_pages_same_origin_and_concurrent_resilience() -> None:
    import asyncio

    careers_url = "https://northstar.example/careers/"
    ok_detail_url = "https://northstar.example/careers/jobs/ok-1"
    fail_detail_url = "https://northstar.example/careers/jobs/fail-2"
    cross_origin_url = "https://evil.example/careers/jobs/x-3"

    listing_html = f"""
    <section>
      <article class="job-card" data-job-id="ok-1">
        <h2 class="job-title"><a href="{ok_detail_url}">Engineer One</a></h2>
        <p class="job-description">Summary 1</p>
      </article>
      <article class="job-card" data-job-id="fail-2">
        <h2 class="job-title"><a href="{fail_detail_url}">Engineer Two</a></h2>
        <p class="job-description">Summary 2</p>
      </article>
      <article class="job-card" data-job-id="x-3">
        <h2 class="job-title"><a href="{cross_origin_url}">Engineer Three</a></h2>
        <p class="job-description">Summary 3</p>
      </article>
    </section>
    """

    class _ConcurrentFakeBackend(BrowserBackend):
        def __init__(self) -> None:
            super().__init__(max_concurrency=2)
            self.urls_fetched: list[str] = []
            self.in_flight = 0
            self.max_in_flight = 0

        async def _fetch_html_impl(
            self,
            url: str,
            *,
            wait_for_selector: str | None = None,
            timeout_ms: int | None = None,
            wait_until: WaitUntil | None = None,
        ) -> str:
            self.urls_fetched.append(url)
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
            try:
                await asyncio.sleep(0.01)
                if url == careers_url:
                    return listing_html
                if url == ok_detail_url:
                    return "<div class='job-detail-description'>Full description 1</div>"
                if url == fail_detail_url:
                    raise RuntimeError("Transient detail timeout")
                if url == cross_origin_url:
                    return "<div class='job-detail-description'>Cross origin detail</div>"
                raise RuntimeError(f"Unexpected URL: {url}")
            finally:
                self.in_flight -= 1

    backend = _ConcurrentFakeBackend()
    company = CompanyConfig(
        id="northstar_resilient",
        name="Northstar Robotics",
        careers_url=careers_url,
        fetcher_type="custom_browser",
        config={"fetch_detail_pages": True},
    )

    outcome = await CustomBrowserFetcher(browser_backend=backend).fetch(company)
    assert outcome.error is None
    assert len(outcome.jobs) == 3
    # Listing + ok_detail_url succeeded; fail_detail_url failed gracefully; cross_origin skipped
    assert outcome.stats.pages_fetched == 2
    assert outcome.jobs[0].raw_description == "Full description 1"
    assert outcome.jobs[1].raw_description == "Summary 2"
    assert outcome.jobs[2].raw_description == "Summary 3"
    assert cross_origin_url not in backend.urls_fetched
    assert backend.max_in_flight <= 2

    # When allow_cross_origin_details=True, cross-origin detail URL is fetched
    backend_allow = _ConcurrentFakeBackend()
    company_allow = CompanyConfig(
        id="northstar_cross_origin",
        name="Northstar Robotics",
        careers_url=careers_url,
        fetcher_type="custom_browser",
        config={"fetch_detail_pages": True, "allow_cross_origin_details": True},
    )
    outcome_allow = await CustomBrowserFetcher(browser_backend=backend_allow).fetch(company_allow)
    assert outcome_allow.error is None
    assert outcome_allow.jobs[2].raw_description == "Cross origin detail"
    assert cross_origin_url in backend_allow.urls_fetched


async def test_custom_browser_handles_invalid_url_and_backend_errors() -> None:
    backend = _FakeBrowserBackend({}, error=RuntimeError("Browser crashed"))
    fetcher = CustomBrowserFetcher(browser_backend=backend)

    invalid_company = CompanyConfig(
        id="bad_url",
        name="Bad URL Co",
        careers_url="not-a-valid-url",
        fetcher_type="custom_browser",
    )
    outcome_invalid = await fetcher.fetch(invalid_company)
    assert outcome_invalid.error is not None
    assert "Invalid careers_url" in outcome_invalid.error
    assert outcome_invalid.jobs == []
    assert outcome_invalid.stats.pages_fetched == 0
    assert backend.calls == []

    valid_company = CompanyConfig(
        id="northstar_err",
        name="Northstar Robotics",
        careers_url="https://northstar.example/careers/",
        fetcher_type="custom_browser",
    )
    outcome_err = await fetcher.fetch(valid_company)
    assert outcome_err.error is not None
    assert "Browser crashed" in outcome_err.error
    assert outcome_err.jobs == []
    assert outcome_err.stats.pages_fetched == 0
