"""Offline unit tests for ApplyGator devtools (ATS inspector and dry-run)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from applygator.core.config import CompanyConfig
from applygator.core.schemas import FetchOutcome, FetchStats, RawJob
from applygator.devtools.dry_run import (
    DryRunReport,
    execute_dry_run,
    format_dry_run_report,
    run_dry_run,
    validate_raw_jobs,
)
from applygator.devtools.inspector import (
    derive_company_id,
    detect_ats,
    detect_ats_details,
    format_inspect_report,
    inspect_careers_url,
    save_snapshot,
)
from applygator.fetchers.base import BaseFetcher


class _FakeHttpClient:
    """In-memory mock matching the HttpClient async interface (zero live network)."""

    def __init__(
        self,
        *,
        text_responses: dict[str, str] | None = None,
        json_responses: dict[str, Any] | None = None,
        post_json_responses: dict[str, Any] | None = None,
        fail_urls: set[str] | None = None,
    ) -> None:
        self._text = text_responses or {}
        self._json = json_responses or {}
        self._post_json = post_json_responses or {}
        self._fail_urls = fail_urls or set()
        self.get_text_calls: list[str] = []
        self.get_json_calls: list[str] = []
        self.post_json_calls: list[tuple[str, Any]] = []

    async def get_text(self, url: str, **kwargs: Any) -> str:
        self.get_text_calls.append(url)
        if url in self._fail_urls:
            raise RuntimeError(f"Mock GET text failure for {url}")
        return self._text[url]

    async def get_json(self, url: str, **kwargs: Any) -> Any:
        self.get_json_calls.append(url)
        if url in self._fail_urls:
            raise RuntimeError(f"Mock GET JSON failure for {url}")
        return self._json[url]

    async def post_json(
        self,
        url: str,
        json_body: dict[str, Any] | list[Any] | None = None,
        **kwargs: Any,
    ) -> Any:
        self.post_json_calls.append((url, json_body))
        if url in self._fail_urls:
            raise RuntimeError(f"Mock POST JSON failure for {url}")
        return self._post_json[url]


class _StubFetcher(BaseFetcher):
    """Deterministic in-memory fetcher for offline dry-run tests."""

    def __init__(self, outcome: FetchOutcome) -> None:
        self._outcome = outcome

    async def fetch(self, company: CompanyConfig) -> FetchOutcome:
        return self._outcome


# ---------------------------------------------------------------------------
# ATS Detection & Token Extraction
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "expected_token", "expected_api"),
    [
        (
            "https://boards.greenhouse.io/stripe",
            "stripe",
            "https://boards-api.greenhouse.io/v1/boards/stripe/jobs?content=true",
        ),
        (
            "https://job-boards.greenhouse.io/airbnb/jobs/12345",
            "airbnb",
            "https://boards-api.greenhouse.io/v1/boards/airbnb/jobs?content=true",
        ),
        (
            "https://boards.greenhouse.io/embed/job_board?for=figma",
            "figma",
            "https://boards-api.greenhouse.io/v1/boards/figma/jobs?content=true",
        ),
        (
            "https://boards-api.greenhouse.io/v1/boards/databricks/jobs",
            "databricks",
            "https://boards-api.greenhouse.io/v1/boards/databricks/jobs?content=true",
        ),
    ],
)
def test_detect_greenhouse_variants(
    url: str, expected_token: str, expected_api: str
) -> None:
    details = detect_ats_details(url)
    assert details.ats_type == "greenhouse"
    assert details.token == expected_token
    assert details.api_url == expected_api
    assert details.api_method == "GET"
    assert details.config_hints == {"board_token": expected_token}
    assert detect_ats(url) == "greenhouse"


def test_detect_greenhouse_embedded_in_html() -> None:
    html = (
        '<html><script src="https://boards.greenhouse.io/embed/job_board/js?for=acme_corp">'
        "</script></html>"
    )
    details = detect_ats_details("https://acme.example.com/careers", html)
    assert details.ats_type == "greenhouse"
    assert details.token == "acme_corp"
    assert (
        details.api_url
        == "https://boards-api.greenhouse.io/v1/boards/acme_corp/jobs?content=true"
    )


def test_detect_lever_us_and_eu() -> None:
    us = detect_ats_details("https://jobs.lever.co/netflix/abc-123")
    assert us.ats_type == "lever"
    assert us.token == "netflix"
    assert us.api_url == "https://api.lever.co/v0/postings/netflix?mode=json"
    assert us.config_hints == {"site": "netflix"}

    eu = detect_ats_details("https://jobs.eu.lever.co/eurocorp")
    assert eu.ats_type == "lever"
    assert eu.token == "eurocorp"
    assert eu.api_url == "https://api.eu.lever.co/v0/postings/eurocorp?mode=json"
    assert eu.config_hints == {"site": "eurocorp", "region": "eu"}


def test_detect_ashby_url_and_html() -> None:
    direct = detect_ats_details("https://jobs.ashbyhq.com/linear")
    assert direct.ats_type == "ashby"
    assert direct.token == "linear"
    assert direct.api_url == "https://api.ashbyhq.com/posting-api/job-board/linear"
    assert direct.config_hints == {"job_board_name": "linear"}

    html = '<iframe src="https://jobs.ashbyhq.com/notion?embed"></iframe>'
    embedded = detect_ats_details("https://notion.so/careers", html)
    assert embedded.ats_type == "ashby"
    assert embedded.token == "notion"
    assert embedded.config_hints == {"job_board_name": "notion"}


def test_detect_workday_board_and_cxs() -> None:
    board = detect_ats_details("https://acme.wd5.myworkdayjobs.com/en-US/External")
    assert board.ats_type == "workday"
    assert board.token == "acme/External"
    assert board.api_url == "https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/External/jobs"
    assert board.api_method == "POST"
    assert board.api_payload == {
        "appliedFacets": {},
        "limit": 20,
        "offset": 0,
        "searchText": "",
    }
    assert board.config_hints == {
        "host": "acme.wd5.myworkdayjobs.com",
        "tenant": "acme",
        "site": "External",
    }

    cxs = detect_ats_details("https://corp.wd1.myworkdayjobs.com/wday/cxs/corp/Careers/jobs")
    assert cxs.ats_type == "workday"
    assert cxs.token == "corp/Careers"
    assert cxs.api_url == "https://corp.wd1.myworkdayjobs.com/wday/cxs/corp/Careers/jobs"


def test_detect_smartrecruiters_url_and_html() -> None:
    direct = detect_ats_details("https://careers.smartrecruiters.com/Visa")
    assert direct.ats_type == "smartrecruiters"
    assert direct.token == "Visa"
    assert (
        direct.api_url
        == "https://api.smartrecruiters.com/v1/companies/Visa/postings?limit=100"
    )
    assert direct.config_hints == {"company_identifier": "Visa"}

    html = (
        '<a href="https://api.smartrecruiters.com/v1/companies/BoschGroup/postings">Jobs</a>'
    )
    embedded = detect_ats_details("https://bosch.example.com/jobs", html)
    assert embedded.ats_type == "smartrecruiters"
    assert embedded.token == "BoschGroup"


def test_detect_unknown_custom_site() -> None:
    details = detect_ats_details(
        "https://custom.example.com/careers",
        "<html><body><h1>Open Roles</h1><p>Enjoy your workday with us!</p></body></html>",
    )
    assert details.ats_type is None
    assert details.token is None
    assert details.api_url is None


def test_derive_company_id_prefers_ats_token_and_sanitizes() -> None:
    assert derive_company_id("https://boards.greenhouse.io/stripe") == "stripe"
    assert derive_company_id("https://acme.wd5.myworkdayjobs.com/en-US/External") == "acme"
    assert derive_company_id("https://careers.my-startup.io/openings") == "my_startup"
    assert derive_company_id("https://www.example-corp.com/jobs") == "example_corp"


# ---------------------------------------------------------------------------
# Snapshot Saving & inspect_careers_url (Mocked HTTP)
# ---------------------------------------------------------------------------


def test_save_snapshot_json_and_html(tmp_path: Path) -> None:
    json_path = save_snapshot("acme", {"jobs": [{"id": 1}]}, ext="json", fixtures_root=tmp_path)
    assert json_path == tmp_path / "acme" / "snapshot.json"
    assert json.loads(json_path.read_text(encoding="utf-8")) == {"jobs": [{"id": 1}]}

    html_path = save_snapshot("beta", "<html><body>Jobs</body></html>", fixtures_root=tmp_path)
    assert html_path == tmp_path / "beta" / "snapshot.html"
    assert "Jobs" in html_path.read_text(encoding="utf-8")


async def test_inspect_careers_url_probes_greenhouse_json_directly(tmp_path: Path) -> None:
    api_url = "https://boards-api.greenhouse.io/v1/boards/stripe/jobs?content=true"
    fake_http = _FakeHttpClient(
        json_responses={
            api_url: {
                "jobs": [
                    {"id": 101, "title": "Software Engineer"},
                    {"id": 102, "title": "ML Engineer"},
                ]
            }
        }
    )

    result = await inspect_careers_url(
        "https://boards.greenhouse.io/stripe",
        fixtures_root=tmp_path,
        http_client=fake_http,  # type: ignore[arg-type]
    )

    assert result.company_id == "stripe"
    assert result.detection.ats_type == "greenhouse"
    assert result.detection.token == "stripe"
    assert result.snapshot_format == "json"
    assert result.snapshot_path == tmp_path / "stripe" / "snapshot.json"
    assert result.probed_api is True
    assert result.probe_error is None
    assert result.probe_job_count == 2
    assert fake_http.get_json_calls == [api_url]
    assert fake_http.get_text_calls == []

    report = format_inspect_report(result)
    assert "Detected ATS: greenhouse" in report
    assert "ATS Token: stripe" in report
    assert "(2 jobs)" in report
    assert "snapshot.json (json)" in report


async def test_inspect_careers_url_probes_workday_via_post_json(tmp_path: Path) -> None:
    cxs_url = "https://acme.wd1.myworkdayjobs.com/wday/cxs/acme/External/jobs"
    fake_http = _FakeHttpClient(
        post_json_responses={
            cxs_url: {"total": 14, "jobPostings": [{"title": "Backend Intern"}]}
        }
    )

    result = await inspect_careers_url(
        "https://acme.wd1.myworkdayjobs.com/en-US/External",
        fixtures_root=tmp_path,
        http_client=fake_http,  # type: ignore[arg-type]
    )

    assert result.detection.ats_type == "workday"
    assert result.snapshot_format == "json"
    assert result.probed_api is True
    assert result.probe_job_count == 14
    assert len(fake_http.post_json_calls) == 1
    assert fake_http.post_json_calls[0][0] == cxs_url


async def test_inspect_careers_url_discovers_embedded_ats_then_probes_json(
    tmp_path: Path,
) -> None:
    careers_url = "https://startup.example.com/careers"
    lever_api = "https://api.lever.co/v0/postings/startup-inc?mode=json"
    fake_http = _FakeHttpClient(
        text_responses={
            careers_url: (
                '<html><body><a href="https://jobs.lever.co/startup-inc">Apply</a></body></html>'
            )
        },
        json_responses={
            lever_api: [{"id": "a", "text": "SWE Intern"}, {"id": "b", "text": "SRE"}]
        },
    )

    result = await inspect_careers_url(
        careers_url,
        company_id="startup_inc",
        fixtures_root=tmp_path,
        http_client=fake_http,  # type: ignore[arg-type]
    )

    assert result.company_id == "startup_inc"
    assert result.detection.ats_type == "lever"
    assert result.detection.token == "startup-inc"
    assert result.snapshot_format == "json"
    assert result.snapshot_path == tmp_path / "startup_inc" / "snapshot.json"
    assert result.probe_job_count == 2
    assert fake_http.get_text_calls == [careers_url]
    assert fake_http.get_json_calls == [lever_api]


async def test_inspect_careers_url_falls_back_to_html_when_probe_fails(
    tmp_path: Path,
) -> None:
    careers_url = "https://boards.greenhouse.io/privateco"
    api_url = "https://boards-api.greenhouse.io/v1/boards/privateco/jobs?content=true"
    fake_http = _FakeHttpClient(
        text_responses={careers_url: "<html><body>Private Board</body></html>"},
        fail_urls={api_url},
    )

    result = await inspect_careers_url(
        careers_url,
        fixtures_root=tmp_path,
        http_client=fake_http,  # type: ignore[arg-type]
    )

    assert result.detection.ats_type == "greenhouse"
    assert result.probed_api is True
    assert result.probe_error is not None
    assert result.snapshot_format == "html"
    assert result.snapshot_path == tmp_path / "privateco" / "snapshot.html"
    assert "Private Board" in result.snapshot_path.read_text(encoding="utf-8")


async def test_inspect_careers_url_custom_html_and_custom_json(tmp_path: Path) -> None:
    html_url = "https://custom.example.com/careers"
    json_url = "https://api.custom.example.com/jobs.json"
    fake_http = _FakeHttpClient(
        text_responses={
            html_url: "<html><body><div>Custom Careers Page</div></body></html>",
            json_url: '{"jobs": [{"title": "Platform Engineer"}]}',
        }
    )

    html_result = await inspect_careers_url(
        html_url,
        company_id="custom_html",
        fixtures_root=tmp_path,
        http_client=fake_http,  # type: ignore[arg-type]
    )
    assert html_result.detection.ats_type is None
    assert html_result.snapshot_format == "html"
    assert html_result.snapshot_path == tmp_path / "custom_html" / "snapshot.html"

    json_result = await inspect_careers_url(
        json_url,
        company_id="custom_json",
        fixtures_root=tmp_path,
        http_client=fake_http,  # type: ignore[arg-type]
    )
    assert json_result.detection.ats_type is None
    assert json_result.snapshot_format == "json"
    assert json_result.snapshot_path == tmp_path / "custom_json" / "snapshot.json"
    assert json_result.probe_job_count == 1


# ---------------------------------------------------------------------------
# Dry-Run Execution, Invariants, and Reporting
# ---------------------------------------------------------------------------


def test_validate_raw_jobs_detects_all_invariant_violations() -> None:
    jobs = [
        RawJob(
            external_job_id="100",
            canonical_url="https://acme.example.com/jobs/100",
            title="Software Engineer",
        ),
        RawJob(
            external_job_id="101",
            canonical_url="/relative/path",
            title="   ",
        ),
        RawJob(
            external_job_id="100",
            canonical_url="https://acme.example.com/jobs/100-dup",
            title="Duplicate External ID",
        ),
        RawJob(
            external_job_id=None,
            canonical_url="https://acme.example.com/jobs/no-id",
            title="No External ID 1",
        ),
        RawJob(
            external_job_id=None,
            canonical_url="https://acme.example.com/jobs/no-id",
            title="No External ID 2",
        ),
    ]

    violations = validate_raw_jobs(jobs)
    codes = [(v.index, v.code) for v in violations]
    assert codes == [
        (1, "empty_title"),
        (1, "invalid_url"),
        (2, "duplicate_key"),
        (4, "duplicate_key"),
    ]


async def test_execute_dry_run_measures_duration_and_formats_three_samples() -> None:
    company = CompanyConfig(
        id="acme",
        name="Acme Corp",
        careers_url="https://boards.greenhouse.io/acme",
        fetcher_type="greenhouse",
    )
    jobs = [
        RawJob(
            external_job_id=f"job-{i}",
            canonical_url=f"https://boards.greenhouse.io/acme/jobs/{i}",
            title=f"Engineer {i}",
            location="Remote",
        )
        for i in range(1, 6)
    ]
    stub = _StubFetcher(
        FetchOutcome(
            jobs=jobs,
            stats=FetchStats(pages_fetched=2, jobs_found=0, duration_ms=0),
        )
    )

    report = await execute_dry_run(company, fetcher=stub)

    assert report.is_valid is True
    assert report.duration_ms >= 0
    assert report.outcome.stats.pages_fetched == 2
    assert report.outcome.stats.jobs_found == 5
    assert report.outcome.stats.duration_ms == report.duration_ms
    assert report.violations == []

    formatted = format_dry_run_report(report)
    assert "Jobs found: 5 | Pages: 2" in formatted
    assert f"Duration: {report.duration_ms} ms" in formatted
    assert "Invariants: PASS (0 violations)" in formatted
    assert "Sample jobs (showing 3 of 5):" in formatted
    assert "Engineer 1" in formatted
    assert "Engineer 3" in formatted
    assert "Engineer 4" not in formatted


async def test_execute_dry_run_reports_violations_and_errors() -> None:
    company = CompanyConfig(
        id="broken",
        name="Broken Corp",
        careers_url="https://broken.example.com/careers",
        fetcher_type="custom_broken",
    )
    stub = _StubFetcher(
        FetchOutcome(
            jobs=[
                RawJob(
                    external_job_id="dup",
                    canonical_url="not-a-url",
                    title="",
                ),
                RawJob(
                    external_job_id="dup",
                    canonical_url="https://broken.example.com/jobs/2",
                    title="Valid Title",
                ),
            ],
            stats=FetchStats(pages_fetched=1),
            error="Partial pagination failure",
        )
    )

    report = await execute_dry_run(company, fetcher=stub)
    assert report.is_valid is False
    assert len(report.violations) == 3

    formatted = format_dry_run_report(report)
    assert "Error: Partial pagination failure" in formatted
    assert "Invariants: FAIL (3 violations)" in formatted
    assert "[empty_title]" in formatted
    assert "[invalid_url]" in formatted
    assert "[duplicate_key]" in formatted


async def test_run_dry_run_backward_compatible_wrapper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    company = CompanyConfig(
        id="acme",
        name="Acme Corp",
        careers_url="https://boards.greenhouse.io/acme",
        fetcher_type="greenhouse",
    )
    expected_job = RawJob(
        external_job_id="1",
        canonical_url="https://boards.greenhouse.io/acme/jobs/1",
        title="Software Engineer",
    )
    stub = _StubFetcher(
        FetchOutcome(jobs=[expected_job], stats=FetchStats(pages_fetched=1))
    )
    monkeypatch.setattr("applygator.devtools.dry_run.get_fetcher", lambda _name: stub)

    outcome = await run_dry_run(company)
    assert len(outcome.jobs) == 1
    assert outcome.stats.jobs_found == 1
    assert outcome.stats.pages_fetched == 1


def test_cli_dry_run_exits_nonzero_on_invalid_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from applygator.cli import app as cli_app
    from typer.testing import CliRunner

    company = CompanyConfig(
        id="broken",
        name="Broken Corp",
        careers_url="https://broken.example.com/careers",
        fetcher_type="greenhouse",
    )
    bad_report = DryRunReport(
        company_id="broken",
        fetcher_type="greenhouse",
        outcome=FetchOutcome(
            jobs=[RawJob(external_job_id="1", canonical_url="not-a-url", title="")],
            stats=FetchStats(pages_fetched=1, jobs_found=1, duration_ms=12),
        ),
        duration_ms=12,
        violations=validate_raw_jobs(
            [RawJob(external_job_id="1", canonical_url="not-a-url", title="")]
        ),
    )

    async def _fake_execute(_company: CompanyConfig) -> DryRunReport:
        return bad_report

    monkeypatch.setattr("applygator.cli.load_companies_config", lambda _path: [company])
    monkeypatch.setattr("applygator.cli.execute_dry_run", _fake_execute)

    runner = CliRunner()
    result = runner.invoke(cli_app, ["dev", "dry-run", "broken"])
    assert result.exit_code == 1
    assert "Invariants: FAIL" in result.output


def test_cli_dry_run_exits_zero_on_valid_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from applygator.cli import app as cli_app
    from typer.testing import CliRunner

    company = CompanyConfig(
        id="acme",
        name="Acme Corp",
        careers_url="https://boards.greenhouse.io/acme",
        fetcher_type="greenhouse",
    )
    good_job = RawJob(
        external_job_id="1",
        canonical_url="https://boards.greenhouse.io/acme/jobs/1",
        title="Backend Engineer",
        location="Remote",
    )
    good_report = DryRunReport(
        company_id="acme",
        fetcher_type="greenhouse",
        outcome=FetchOutcome(
            jobs=[good_job],
            stats=FetchStats(pages_fetched=1, jobs_found=1, duration_ms=5),
        ),
        duration_ms=5,
        violations=[],
    )

    async def _fake_execute(_company: CompanyConfig) -> DryRunReport:
        return good_report

    monkeypatch.setattr("applygator.cli.load_companies_config", lambda _path: [company])
    monkeypatch.setattr("applygator.cli.execute_dry_run", _fake_execute)

    runner = CliRunner()
    result = runner.invoke(cli_app, ["dev", "dry-run", "acme"])
    assert result.exit_code == 0
    assert "Invariants: PASS" in result.output


def test_detect_ultipro_variants_and_token_extraction() -> None:
    board_id = "99999999-8888-7777-6666-555555555555"
    url_ca = f"https://recruiting.ultipro.ca/ACM1001ACME/JobBoard/{board_id}/?q=&o=postedDateDesc"
    details = detect_ats_details(url_ca)
    assert details.ats_type == "ultipro"
    assert details.token == f"ACM1001ACME/{board_id}"
    assert details.api_method == "POST"
    assert (
        details.api_url
        == f"https://recruiting.ultipro.ca/ACM1001ACME/JobBoard/{board_id}/JobBoardView/LoadSearchResults"
    )
    assert details.api_payload is not None
    assert details.api_payload["opportunitySearch"]["Top"] == 50
    assert details.config_hints == {
        "host": "recruiting.ultipro.ca",
        "tenant": "ACM1001ACME",
        "board_id": board_id,
    }
    assert derive_company_id(url_ca) == "acm1001acme"

    embedded_html = (
        f'<iframe src="https://recruiting2.ultipro.com/TEN2000/JobBoard/{board_id}/"></iframe>'
    )
    embedded = detect_ats_details("https://careers.example.com/jobs", embedded_html)
    assert embedded.ats_type == "ultipro"
    assert embedded.config_hints["host"] == "recruiting2.ultipro.com"
    assert embedded.config_hints["tenant"] == "TEN2000"
    assert embedded.config_hints["board_id"] == board_id


async def test_inspect_ultipro_probes_load_search_results_and_saves_json(tmp_path: Path) -> None:
    board_id = "99999999-8888-7777-6666-555555555555"
    careers_url = f"https://recruiting2.ultipro.com/ACM2002/JobBoard/{board_id}/"
    api_url = (
        f"https://recruiting2.ultipro.com/ACM2002/JobBoard/{board_id}/JobBoardView/LoadSearchResults"
    )
    fake_http = _FakeHttpClient(
        text_responses={careers_url: "<html><body>UltiPro Board</body></html>"},
        post_json_responses={
            api_url: {"opportunities": [{"Id": "1", "Title": "Engineer"}], "totalCount": 1}
        },
    )

    result = await inspect_careers_url(
        careers_url,
        fixtures_root=tmp_path,
        http_client=fake_http,  # type: ignore[arg-type]
    )
    assert result.detection.ats_type == "ultipro"
    assert result.snapshot_format == "json"
    assert result.snapshot_path == tmp_path / "acm2002" / "snapshot.json"
    saved = json.loads(result.snapshot_path.read_text(encoding="utf-8"))
    assert saved["totalCount"] == 1
    assert len(fake_http.post_json_calls) == 1
    assert fake_http.post_json_calls[0][0] == api_url


# ---------------------------------------------------------------------------
# CLI dev inspect Workday Auto-Detection & YAML Snippet Formatting
# ---------------------------------------------------------------------------


def test_parse_workday_url_standard_localized_and_trailing_slashes() -> None:
    from applygator.cli import parse_workday_url

    assert parse_workday_url("https://acme.wd5.myworkdayjobs.com/External/") == {
        "host": "acme.wd5.myworkdayjobs.com",
        "tenant": "acme",
        "site": "External",
    }
    assert parse_workday_url("https://globex.wd1.myworkdayjobs.com/en-US/GlobalCareers/") == {
        "host": "globex.wd1.myworkdayjobs.com",
        "tenant": "globex",
        "site": "GlobalCareers",
    }
    assert parse_workday_url(
        "https://corp.wd3.myworkdayjobs.com/wday/cxs/custom_tenant/Campus/jobs"
    ) == {
        "host": "corp.wd3.myworkdayjobs.com",
        "tenant": "custom_tenant",
        "site": "Campus",
    }
    assert parse_workday_url("https://boards.greenhouse.io/acme") is None
    assert parse_workday_url("https://acme.wd5.myworkdayjobs.com/") is None


async def test_probe_workday_board_sends_limit_1() -> None:
    from applygator.cli import probe_workday_board

    expected_api = "https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/External/jobs"
    fake_http = _FakeHttpClient(
        post_json_responses={
            expected_api: {
                "total": 42,
                "jobPostings": [{"title": "Senior Backend Engineer"}],
            }
        }
    )

    probed = await probe_workday_board(
        "acme.wd5.myworkdayjobs.com",
        "acme",
        "External",
        http_client=fake_http,  # type: ignore[arg-type]
    )
    assert probed["total"] == 42
    assert fake_http.post_json_calls == [
        (
            expected_api,
            {"appliedFacets": {}, "limit": 1, "offset": 0, "searchText": ""},
        )
    ]


def test_cli_dev_inspect_workday_probes_limit_1_and_formats_yaml_snippet(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from applygator.cli import app as cli_app
    from applygator.core.http import HttpClient
    from typer.testing import CliRunner

    careers_url = "https://acme.wd5.myworkdayjobs.com/en-US/External/"
    expected_api = "https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/External/jobs"
    cli_calls: list[tuple[str, Any]] = []

    async def _fake_aenter(self: HttpClient) -> HttpClient:
        return self

    async def _fake_aexit(self: HttpClient, *args: Any) -> None:
        return None

    async def _fake_post_json(
        self: HttpClient,
        url: str,
        json_body: dict[str, Any] | list[Any] | None = None,
        **kwargs: Any,
    ) -> Any:
        cli_calls.append((url, json_body))
        return {"total": 42, "jobPostings": [{"title": "Senior Backend Engineer"}]}

    monkeypatch.setattr(HttpClient, "__aenter__", _fake_aenter)
    monkeypatch.setattr(HttpClient, "__aexit__", _fake_aexit)
    monkeypatch.setattr(HttpClient, "post_json", _fake_post_json)
    monkeypatch.setattr(
        "applygator.devtools.inspector.save_snapshot",
        lambda slug, content, ext="json", fixtures_root=tmp_path: save_snapshot(
            slug, content, ext=ext, fixtures_root=tmp_path
        ),
    )

    runner = CliRunner()
    result = runner.invoke(cli_app, ["dev", "inspect", careers_url])
    assert result.exit_code == 0
    assert cli_calls == [
        (
            expected_api,
            {"appliedFacets": {}, "limit": 1, "offset": 0, "searchText": ""},
        )
    ]
    assert "Detected ATS: workday" in result.output
    assert "Total jobs reported: 42" in result.output
    assert "fetcher_type: workday" in result.output
    assert "host: acme.wd5.myworkdayjobs.com" in result.output
    assert "tenant: acme" in result.output
    assert "site: External" in result.output
    assert "fetch_details: true" in result.output
    assert "max_jobs: 200" in result.output
    assert (tmp_path / "acme" / "snapshot.json").is_file()


# ---------------------------------------------------------------------------
# CLI dev re-enrich backfill tests
# ---------------------------------------------------------------------------


async def test_execute_re_enrich_respects_company_limit_missing_and_force(tmp_path: Path) -> None:
    from datetime import UTC, datetime

    from applygator.cli import execute_re_enrich
    from applygator.core.config import AppSettings, CompanyConfig
    from applygator.core.storage import (
        StorageRepository,
        create_engine_and_sessionmaker,
        init_db,
    )
    from applygator.enricher import AIEnricher, DecisionEnricher

    db_path = tmp_path / "re_enrich.db"
    settings = AppSettings(database_url=f"sqlite+aiosqlite:///{db_path}")

    engine, sessionmaker = create_engine_and_sessionmaker(settings.database_url)
    await init_db(engine)
    repo = StorageRepository(sessionmaker)
    await repo.upsert_companies(
        [
            CompanyConfig(
                id="alpha",
                name="Alpha Robotics",
                careers_url="https://alpha.example.com/careers",
                fetcher_type="greenhouse",
            ),
            CompanyConfig(
                id="beta",
                name="Beta Systems",
                careers_url="https://beta.example.com/careers",
                fetcher_type="greenhouse",
            ),
        ]
    )
    now = datetime.now(UTC)
    await repo.sync_fetch_outcome(
        "alpha",
        FetchOutcome(
            jobs=[
                RawJob(
                    external_job_id="a1",
                    canonical_url="https://alpha.example.com/jobs/a1",
                    title="Robotics Intern",
                    raw_description="Winter 2027 4-month co-op",
                ),
                RawJob(
                    external_job_id="a2",
                    canonical_url="https://alpha.example.com/jobs/a2",
                    title="Firmware Intern",
                    raw_description="Summer 2027 8-month co-op",
                ),
            ]
        ),
        now,
    )
    await repo.sync_fetch_outcome(
        "beta",
        FetchOutcome(
            jobs=[
                RawJob(
                    external_job_id="b1",
                    canonical_url="https://beta.example.com/jobs/b1",
                    title="Mechanical Intern",
                    raw_description="Fall 2027 4-month co-op",
                )
            ]
        ),
        now,
    )
    await engine.dispose()

    class _FakeDecisions:
        def __init__(self) -> None:
            self.calls = 0

        async def decide(
            self, *, model: str, contents: str, questions: list[dict[str, Any]]
        ) -> dict[str, Any]:
            self.calls += 1
            return {
                "answers": [
                    {"id": "is_internship", "probability": 0.91},
                    {"id": "term_winter_2027", "probability": 0.80},
                    {"id": "dur_4m", "probability": 0.85},
                    {"id": "disc_robotics", "probability": 0.78},
                    {"id": "workplace_type", "choice": "hybrid", "confidence": 0.85},
                    {"id": "mentions_pay", "probability": 0.60},
                    {"id": "mentions_specific_dates", "probability": 0.10},
                ]
            }

    class _FakeGenAI:
        def __init__(self) -> None:
            self.decisions = _FakeDecisions()

            class _Aio:
                def __init__(self, decisions: _FakeDecisions) -> None:
                    self.decisions = decisions

            self.aio = _Aio(self.decisions)

    fake_client = _FakeGenAI()
    decision = DecisionEnricher(client=fake_client)
    ai = AIEnricher(api_key=None)

    # 1. --company-id alpha --limit 1 -> processes exactly 1 job in place
    s1 = await execute_re_enrich(
        settings=settings,
        company_id="alpha",
        limit=1,
        only_missing_decision=True,
        force=False,
        decision_enricher=decision,
        ai_enricher=ai,
    )
    assert s1.processed == 1
    assert s1.enriched == 1
    assert s1.escalated_to_generative == 1
    assert s1.errors == 0
    assert fake_client.decisions.calls == 1

    # 2. --company-id alpha --only-missing-decision -> processes only the 1 remaining alpha job
    s2 = await execute_re_enrich(
        settings=settings,
        company_id="alpha",
        only_missing_decision=True,
        force=False,
        decision_enricher=decision,
        ai_enricher=ai,
    )
    assert s2.processed == 1
    assert s2.enriched == 1
    assert fake_client.decisions.calls == 2

    # 3. Running again with --only-missing-decision on alpha -> 0 jobs (all classified)
    s3 = await execute_re_enrich(
        settings=settings,
        company_id="alpha",
        only_missing_decision=True,
        force=False,
        decision_enricher=decision,
        ai_enricher=ai,
    )
    assert s3.processed == 0

    # 4. --company-id alpha --force -> re-runs both already-classified alpha jobs
    s4 = await execute_re_enrich(
        settings=settings,
        company_id="alpha",
        only_missing_decision=True,
        force=True,
        decision_enricher=decision,
        ai_enricher=ai,
    )
    assert s4.processed == 2
    assert s4.enriched == 2

    # Verify zero duplicate rows and beta remained untouched (decision_model_version is None)
    engine2, sessionmaker2 = create_engine_and_sessionmaker(settings.database_url)
    try:
        repo2 = StorageRepository(sessionmaker2)
        all_jobs = await repo2.list_jobs(is_active=None)
        assert all_jobs.total == 3
        by_ext = {j.external_job_id: j for j in all_jobs.items}
        assert by_ext["a1"].decision_model_version == "gemini-decision-1"
        assert by_ext["a2"].decision_model_version == "gemini-decision-1"
        assert by_ext["b1"].decision_model_version is None
    finally:
        await engine2.dispose()


def test_save_snapshot_sanitizes_and_enforces_containment(tmp_path: Path) -> None:
    fixtures_root = tmp_path / "fixtures"
    fixtures_root.mkdir()

    # Path traversal characters in company_id are sanitized to a safe slug inside fixtures_root.
    saved = save_snapshot(
        "../../etc/passwd",
        "<html><body>Safe</body></html>",
        fixtures_root=fixtures_root,
    )
    assert saved == fixtures_root / "etc_passwd" / "snapshot.html"
    assert saved.resolve().is_relative_to(fixtures_root.resolve())

    # Symlink escaping fixtures_root is rejected with ValueError.
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    escape_link = fixtures_root / "escape"
    escape_link.symlink_to(outside_dir, target_is_directory=True)
    with pytest.raises(ValueError, match="escapes fixtures root"):
        save_snapshot("escape", "<html></html>", fixtures_root=fixtures_root)

    # Path traversal in extension is rejected with ValueError.
    with pytest.raises(ValueError, match="escapes fixtures root"):
        save_snapshot(
            "acme",
            "<html></html>",
            ext="html/../../../evil",
            fixtures_root=fixtures_root,
        )


def test_cli_serve_defaults_to_localhost(monkeypatch: pytest.MonkeyPatch) -> None:
    from applygator.cli import app as cli_app
    from typer.testing import CliRunner

    captured: dict[str, Any] = {}

    def _fake_uvicorn_run(app_target: str, **kwargs: Any) -> None:
        captured["app_target"] = app_target
        captured.update(kwargs)

    monkeypatch.setattr("applygator.cli.uvicorn.run", _fake_uvicorn_run)

    runner = CliRunner()
    result = runner.invoke(cli_app, ["serve"])
    assert result.exit_code == 0
    assert captured["host"] == "127.0.0.1"
    assert captured["port"] == 8000
    assert captured["workers"] == 1


def test_cli_dev_inspect_logs_warning_on_workday_probe_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    import logging

    from applygator.cli import app as cli_app
    from applygator.devtools.inspector import AtsDetectionResult, InspectResult
    from typer.testing import CliRunner

    careers_url = "https://acme.wd5.myworkdayjobs.com/en-US/External/"

    async def _failing_workday(*args: Any, **kwargs: Any) -> str:
        raise RuntimeError("Workday 503 unavailable")

    async def _fake_inspect_careers_url(
        url: str, *, company_id: str | None = None
    ) -> InspectResult:
        return InspectResult(
            company_id=company_id or "acme",
            careers_url=url,
            detection=AtsDetectionResult(ats_type="workday"),
            snapshot_path=tmp_path / "acme" / "snapshot.html",
            snapshot_format="html",
        )

    monkeypatch.setattr("applygator.cli._inspect_workday_url", _failing_workday)
    monkeypatch.setattr("applygator.cli.inspect_careers_url", _fake_inspect_careers_url)

    runner = CliRunner()
    with caplog.at_level(logging.WARNING, logger="applygator.cli"):
        result = runner.invoke(cli_app, ["dev", "inspect", careers_url])

    assert result.exit_code == 0
    assert "Detected ATS: workday" in result.output
    assert any(
        "Workday probe failed" in rec.message and "Workday 503 unavailable" in rec.message
        for rec in caplog.records
    )


async def test_execute_re_enrich_streams_batches_without_n_plus_1_get_job(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import UTC, datetime

    from applygator.cli import execute_re_enrich
    from applygator.core.config import AppSettings, CompanyConfig
    from applygator.core.storage import (
        StorageRepository,
        create_engine_and_sessionmaker,
        init_db,
    )
    from applygator.enricher import AIEnricher, DecisionEnricher

    db_path = tmp_path / "re_enrich_stream.db"
    settings = AppSettings(
        database_url=f"sqlite+aiosqlite:///{db_path}",
        ai_batch_size=2,
    )

    engine, sessionmaker = create_engine_and_sessionmaker(settings.database_url)
    await init_db(engine)
    repo = StorageRepository(sessionmaker)
    await repo.upsert_companies(
        [
            CompanyConfig(
                id="streamco",
                name="Stream Co",
                careers_url="https://streamco.example.com/careers",
                fetcher_type="greenhouse",
            )
        ]
    )
    now = datetime.now(UTC)
    await repo.sync_fetch_outcome(
        "streamco",
        FetchOutcome(
            jobs=[
                RawJob(
                    external_job_id=f"s{i}",
                    canonical_url=f"https://streamco.example.com/jobs/s{i}",
                    title=f"Software Intern {i}",
                    raw_description=f"Summer 2027 4-month co-op role {i}",
                )
                for i in range(1, 6)
            ]
        ),
        now,
    )
    await engine.dispose()

    async def _forbid_get_job(self: StorageRepository, job_id: int) -> Any:
        raise AssertionError(f"N+1 StorageRepository.get_job({job_id}) should not be called")

    monkeypatch.setattr(StorageRepository, "get_job", _forbid_get_job)

    class _FakeDecisions:
        async def decide(
            self, *, model: str, contents: str, questions: list[dict[str, Any]]
        ) -> dict[str, Any]:
            return {
                "answers": [
                    {"id": "is_internship", "probability": 0.90},
                    {"id": "term_summer_2027", "probability": 0.85},
                    {"id": "dur_4m", "probability": 0.80},
                    {"id": "disc_software", "probability": 0.90},
                    {"id": "workplace_type", "choice": "remote", "confidence": 0.90},
                    {"id": "mentions_pay", "probability": 0.10},
                    {"id": "mentions_specific_dates", "probability": 0.10},
                ]
            }

    class _FakeGenAI:
        def __init__(self) -> None:
            decisions = _FakeDecisions()

            class _Aio:
                def __init__(self, d: _FakeDecisions) -> None:
                    self.decisions = d

            self.aio = _Aio(decisions)

    decision = DecisionEnricher(client=_FakeGenAI())
    ai = AIEnricher(api_key=None)

    # First run with limit=3 across ai_batch_size=2 (2 + 1 streamed batches)
    s1 = await execute_re_enrich(
        settings=settings,
        company_id="streamco",
        limit=3,
        only_missing_decision=True,
        force=False,
        decision_enricher=decision,
        ai_enricher=ai,
    )
    assert s1.processed == 3
    assert s1.enriched == 3
    assert s1.errors == 0

    # Second run with no limit processes remaining 2 jobs
    s2 = await execute_re_enrich(
        settings=settings,
        company_id="streamco",
        limit=None,
        only_missing_decision=True,
        force=False,
        decision_enricher=decision,
        ai_enricher=ai,
    )
    assert s2.processed == 2
    assert s2.enriched == 2
    assert s2.errors == 0


