"""Offline E2E integration seam tests across Fetchers, Storage, Enrichment, Runner, and API."""

from __future__ import annotations

import asyncio
import json
import warnings
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from applygator.api.app import create_app
from applygator.core.browser import PlaywrightBrowserBackend
from applygator.core.config import AppSettings, CompanyConfig
from applygator.core.http import HttpClient
from applygator.core.schemas import (
    EnrichmentStatus,
    FetchOutcome,
    FetchRunStatus,
    JobUserStatus,
)
from applygator.core.storage import (
    StorageRepository,
    create_engine_and_sessionmaker,
    init_db,
)
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"

_ULTIPRO_HOST = "recruiting2.ultipro.com"
_ULTIPRO_TENANT = "ACME1001"
_ULTIPRO_BOARD_ID = "12345678-1234-1234-1234-1234567890ab"
_ULTIPRO_CAREERS_URL = f"https://{_ULTIPRO_HOST}/{_ULTIPRO_TENANT}/JobBoard/{_ULTIPRO_BOARD_ID}"


def _read_json_fixture(rel_path: str) -> Any:
    return json.loads((FIXTURES_DIR / rel_path).read_text(encoding="utf-8"))


def _read_text_fixture(rel_path: str) -> str:
    return (FIXTURES_DIR / rel_path).read_text(encoding="utf-8")


def _five_provider_companies(
    *,
    include_failing: bool = False,
    include_workday: bool = False,
) -> list[dict[str, Any]]:
    companies: list[dict[str, Any]] = [
        {
            "id": "acme_greenhouse",
            "name": "Acme Greenhouse",
            "careers_url": "https://boards.greenhouse.io/acme",
            "fetcher_type": "greenhouse",
            "config": {"board_token": "acme"},
            "enabled": True,
            "poll_interval_hours": 6,
        },
        {
            "id": "acme_lever",
            "name": "Acme Lever",
            "careers_url": "https://jobs.lever.co/acme",
            "fetcher_type": "lever",
            "config": {"site": "acme", "page_size": 2},
            "enabled": True,
            "poll_interval_hours": 6,
        },
        {
            "id": "acme_ashby",
            "name": "Acme Ashby",
            "careers_url": "https://jobs.ashbyhq.com/acme",
            "fetcher_type": "ashby",
            "config": {"job_board_name": "acme"},
            "enabled": True,
            "poll_interval_hours": 6,
        },
        {
            "id": "acme_ultipro",
            "name": "Acme UltiPro",
            "careers_url": _ULTIPRO_CAREERS_URL,
            "fetcher_type": "ultipro",
            "config": {
                "host": _ULTIPRO_HOST,
                "tenant": _ULTIPRO_TENANT,
                "board_id": _ULTIPRO_BOARD_ID,
                "page_size": 2,
                "fetch_details": True,
            },
            "enabled": True,
            "poll_interval_hours": 6,
        },
        {
            "id": "northstar_browser",
            "name": "Northstar Robotics",
            "careers_url": "https://careers.northstar.example/careers",
            "fetcher_type": "custom_browser",
            "config": {
                "wait_for_selector": ".job-card",
                "fetch_detail_pages": True,
                "detail_description_selector": ".job-detail-description",
            },
            "enabled": True,
            "poll_interval_hours": 6,
        },
    ]
    if include_workday:
        companies.append(
            {
                "id": "acme_workday",
                "name": "Acme Workday",
                "careers_url": "https://acme.wd5.myworkdayjobs.com/External",
                "fetcher_type": "workday",
                "config": {
                    "host": "acme.wd5.myworkdayjobs.com",
                    "tenant": "acme",
                    "site": "External",
                    "fetch_details": True,
                    "max_jobs": 200,
                },
                "enabled": True,
                "poll_interval_hours": 6,
            }
        )
    if include_failing:
        companies.append(
            {
                "id": "broken_greenhouse",
                "name": "Broken Co",
                "careers_url": "https://boards.greenhouse.io/broken",
                "fetcher_type": "greenhouse",
                "config": {"board_token": "broken"},
                "enabled": True,
                "poll_interval_hours": 6,
            }
        )
    return companies


def _write_companies_yaml(tmp_path: Path, companies: list[dict[str, Any]]) -> Path:
    path = tmp_path / "companies.yaml"
    path.write_text(yaml.safe_dump({"companies": companies}, sort_keys=False), encoding="utf-8")
    return path


class _OfflineEdgeRouter:
    """Routes all external HttpClient and BrowserBackend calls to saved offline fixtures."""

    def __init__(
        self,
        *,
        ai_handler: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        gate: asyncio.Event | None = None,
    ) -> None:
        self.ai_handler = ai_handler or self._default_ai_response
        self.gate = gate
        self.ai_call_count = 0
        self.ai_requested_job_ids: list[list[int]] = []

        self._gh_payload = _read_json_fixture("greenhouse/jobs.json")
        self._lever_p1 = _read_json_fixture("lever/postings_page1.json")
        self._lever_p2 = _read_json_fixture("lever/postings_page2.json")
        self._ashby_payload = _read_json_fixture("ashby/jobs.json")
        self._ultipro_p1 = _read_json_fixture("ultipro/search_page1.json")
        self._ultipro_p2 = _read_json_fixture("ultipro/search_page2.json")
        self._ultipro_detail_1 = _read_text_fixture("ultipro/detail_opp1.html")
        self._workday_p1 = _read_json_fixture("workday_list_page1.json")
        self._workday_p2 = _read_json_fixture("workday_list_page2.json")
        self._workday_detail_1 = _read_json_fixture("workday_detail.json")
        self._browser_listing = _read_text_fixture("custom_browser/careers.html")
        self._browser_detail_101 = _read_text_fixture("custom_browser/detail_eng_101.html")

    @staticmethod
    def _default_ai_response(payload: dict[str, Any]) -> dict[str, Any]:
        user_content = json.loads(payload["messages"][1]["content"])
        enriched_items: list[dict[str, Any]] = []
        for item in user_content["jobs"]:
            known = item.get("known") or {}
            enriched_items.append(
                {
                    "id": item["id"],
                    "workplace_type": (
                        known.get("workplace_type")
                        if known.get("workplace_type") not in (None, "unknown")
                        else "hybrid"
                    ),
                    "location": item.get("location") or "San Francisco, CA",
                    "pay_min": known.get("pay_min") or 42.0,
                    "pay_max": known.get("pay_max") or 48.0,
                    "pay_currency": known.get("pay_currency") or "USD",
                    "pay_period": known.get("pay_period") or "hour",
                    "pay_raw": "$42-$48/hr",
                }
            )
        return {
            "choices": [
                {
                    "message": {
                        "content": json.dumps({"jobs": enriched_items}),
                    }
                }
            ]
        }

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        router = self

        async def _fake_aenter(self: HttpClient) -> HttpClient:
            return self

        async def _fake_aexit(self: HttpClient, *args: Any) -> None:
            return None

        async def _fake_get_json(self: HttpClient, url: str, **kwargs: Any) -> Any:
            if router.gate is not None:
                await router.gate.wait()
            if url == "https://boards-api.greenhouse.io/v1/boards/acme/jobs?content=true":
                return router._gh_payload
            if url == "https://boards-api.greenhouse.io/v1/boards/broken/jobs?content=true":
                raise RuntimeError("404 Not Found: board 'broken' does not exist")
            if url == "https://api.lever.co/v0/postings/acme?mode=json&limit=2&skip=0":
                return router._lever_p1
            if url == "https://api.lever.co/v0/postings/acme?mode=json&limit=2&skip=2":
                return router._lever_p2
            if url == "https://api.ashbyhq.com/posting-api/job-board/acme?includeCompensation=true":
                return router._ashby_payload
            if url == (
                "https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/External"
                "/job/Toronto/Senior-Software-Engineer_JR1001"
            ):
                return router._workday_detail_1
            if url.startswith("https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/External/job/"):
                return {}
            raise AssertionError(f"Unexpected offline GET JSON URL: {url}")

        async def _fake_post_json(
            self: HttpClient,
            url: str,
            json_body: dict[str, Any] | list[Any] | None = None,
            **kwargs: Any,
        ) -> Any:
            if router.gate is not None:
                await router.gate.wait()
            body = json_body if json_body is not None else kwargs.get("json")
            if url == "https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/External/jobs":
                assert isinstance(body, dict)
                offset = body.get("offset", 0)
                if offset == 0:
                    return router._workday_p1
                if offset == 2:
                    return router._workday_p2
                return {"total": 0, "jobPostings": []}
            if url.endswith("/JobBoardView/LoadSearchResults"):
                assert isinstance(body, dict)
                skip = body["opportunitySearch"]["Skip"]
                if skip == 0:
                    return router._ultipro_p1
                if skip == 2:
                    return router._ultipro_p2
                return {"opportunities": [], "totalCount": 3}
            if url.endswith("/chat/completions"):
                assert isinstance(body, dict)
                router.ai_call_count += 1
                user_msg = json.loads(body["messages"][1]["content"])
                router.ai_requested_job_ids.append([item["id"] for item in user_msg["jobs"]])
                return router.ai_handler(body)
            raise AssertionError(f"Unexpected offline POST JSON URL: {url}")

        async def _fake_get_text(self: HttpClient, url: str, **kwargs: Any) -> str:
            if "opportunityId=11111111-aaaa-4bbb-8ccc-000000000001" in url:
                return router._ultipro_detail_1
            if "OpportunityDetail" in url:
                return "<html><body><main></main></body></html>"
            raise AssertionError(f"Unexpected offline GET text URL: {url}")

        async def _fake_browser_fetch(
            self: PlaywrightBrowserBackend,
            url: str,
            *,
            wait_for_selector: str | None = None,
            timeout_ms: int | None = None,
            wait_until: str | None = None,
        ) -> str:
            if router.gate is not None:
                await router.gate.wait()
            if url == "https://careers.northstar.example/careers":
                return router._browser_listing
            if url == "https://careers.northstar.example/careers/jobs/ns-101":
                return router._browser_detail_101
            if url.startswith("https://careers.northstar.example/") or url.startswith(
                "https://jobs.northstar.example/"
            ):
                return ""
            raise AssertionError(f"Unexpected offline browser URL: {url}")

        monkeypatch.setattr(HttpClient, "__aenter__", _fake_aenter)
        monkeypatch.setattr(HttpClient, "__aexit__", _fake_aexit)
        monkeypatch.setattr(HttpClient, "get_json", _fake_get_json)
        monkeypatch.setattr(HttpClient, "post_json", _fake_post_json)
        monkeypatch.setattr(HttpClient, "get_text", _fake_get_text)
        monkeypatch.setattr(PlaywrightBrowserBackend, "_fetch_html_impl", _fake_browser_fetch)


class _E2EDecisionsAPI:
    async def create(
        self,
        *,
        model: str,
        input: str,
        questions: dict[str, Any],
    ) -> dict[str, Any]:
        lowered = input.lower()
        is_intern = 0.92 if ("intern" in lowered or "co-op" in lowered) else 0.05
        workplace = (
            "remote"
            if "remote" in lowered
            else "hybrid"
            if "hybrid" in lowered
            else "onsite"
            if "on-site" in lowered or "onsite" in lowered
            else "unknown"
        )
        return {
            "answers": {
                "is_internship": {"probability": is_intern},
                "term_summer_2027": {"probability": 0.85 if is_intern >= 0.5 else 0.0},
                "dur_4m": {"probability": 0.85 if is_intern >= 0.5 else 0.0},
                "disc_software": {"probability": 0.85 if "software" in lowered else 0.1},
                "disc_robotics": {"probability": 0.88 if "robotics" in lowered else 0.05},
                "workplace_type": {
                    "choice": workplace,
                    "confidence": 0.90 if workplace != "unknown" else 0.40,
                },
                "mentions_pay": {"probability": 0.75 if is_intern >= 0.5 else 0.10},
                "mentions_specific_dates": {"probability": 0.10},
            }
        }


class _E2EGenAIClient:
    def __init__(self) -> None:
        class _Aio:
            decisions = _E2EDecisionsAPI()

        self.aio = _Aio()


@asynccontextmanager
async def _app_session(
    tmp_path: Path,
    companies: list[dict[str, Any]],
    *,
    ai_api_key: str | None = "test-offline-ai-key",
    db_name: str = "integration_e2e.db",
) -> AsyncIterator[tuple[FastAPI, AsyncClient]]:
    companies_path = _write_companies_yaml(tmp_path, companies)
    db_path = tmp_path / db_name
    settings = AppSettings(
        database_url=f"sqlite+aiosqlite:///{db_path}",
        companies_config_path=str(companies_path),
        settings_config_path=str(tmp_path / "nonexistent_settings.yaml"),
        frontend_dist_dir=str(tmp_path / "nonexistent_dist"),
        ai_api_key=ai_api_key,
        ai_model="gpt-4o-mini",
        ai_batch_size=20,
    )
    app = create_app(settings=settings)
    async with app.router.lifespan_context(app):
        app.state.decision_enricher._client = _E2EGenAIClient()
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield app, client


async def _trigger_refresh_and_wait(app: FastAPI, client: AsyncClient) -> None:
    resp = await client.post("/api/v1/refresh")
    assert resp.status_code == 202
    task = app.state.orchestrator.background_task
    if task is not None:
        await task


async def test_multi_provider_ingestion_and_enrichment_seam(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Seam 1: All 6 providers ingest into SQLite WAL, strip HTML, normalize UTC dates & enrich."""
    router = _OfflineEdgeRouter()
    router.install(monkeypatch)

    async with _app_session(
        tmp_path, _five_provider_companies(include_workday=True)
    ) as (app, client):
        # Verify WAL mode is active on the real SQLite database
        async with app.state.engine.connect() as conn:
            journal_mode = (await conn.execute(text("PRAGMA journal_mode"))).scalar_one()
        assert str(journal_mode).lower() == "wal"

        await _trigger_refresh_and_wait(app, client)

        # Every one of the 6 companies logged a success FetchRun
        runs_resp = await client.get("/api/v1/fetch-runs")
        assert runs_resp.status_code == 200
        runs = runs_resp.json()
        assert len(runs) == 6
        by_company = {run["company_id"]: run for run in runs}
        expected_counts = {
            "acme_greenhouse": 3,
            "acme_lever": 3,
            "acme_ashby": 3,
            "acme_ultipro": 3,
            "northstar_browser": 3,
            "acme_workday": 4,
        }
        assert set(by_company.keys()) == set(expected_counts.keys())
        for company_id, run in by_company.items():
            assert run["status"] == FetchRunStatus.SUCCESS.value, company_id
            assert run["jobs_found"] == expected_counts[company_id], company_id
            assert run["new_jobs"] == expected_counts[company_id], company_id
            assert run["error_message"] is None

        # All 19 jobs persisted and reached enrichment_status == "done"
        jobs_resp = await client.get("/api/v1/jobs", params={"limit": 50})
        assert jobs_resp.status_code == 200
        jobs_body = jobs_resp.json()
        assert jobs_body["total"] == 19
        assert len(jobs_body["items"]) == 19
        assert router.ai_call_count >= 1

        by_title = {item["title"]: item for item in jobs_body["items"]}
        for item in jobs_body["items"]:
            assert item["enrichment_status"] == EnrichmentStatus.DONE.value
            assert "raw_description" not in item

        # Verify normalized UTC posted_date (Greenhouse -05:00 -> UTC, Workday startDate -> UTC)
        gh_backend = by_title["Senior Backend Engineer & Distributed Systems"]
        gh_posted = datetime.fromisoformat(gh_backend["posted_date"])
        assert gh_posted.replace(tzinfo=UTC) == datetime(2025, 1, 20, 14, 0, 0, tzinfo=UTC)
        assert gh_backend["is_internship"] is False

        wd_platform = by_title["Senior Software Engineer, Platform & Infra"]
        assert wd_platform["company_id"] == "acme_workday"
        wd_posted = datetime.fromisoformat(wd_platform["posted_date"])
        assert wd_posted.replace(tzinfo=UTC) == datetime(2025, 3, 10, 0, 0, 0, tzinfo=UTC)
        wd_detail = (await client.get(f"/api/v1/jobs/{wd_platform['id']}")).json()
        assert "Build resilient distributed systems & APIs." in wd_detail["raw_description"]
        assert "Python & Go" in wd_detail["raw_description"]
        assert "<p>" not in wd_detail["raw_description"]
        assert "<script>" not in wd_detail["raw_description"]
        assert "__NOISE__" not in wd_detail["raw_description"]
        assert "&amp;" not in wd_detail["raw_description"]

        # Stage 2A decision + Stage 2B AI populated internship, workplace, disciplines, and pay
        gh_intern = by_title["Software Engineering Intern (Summer 2026)"]
        assert gh_intern["is_internship"] is True
        assert gh_intern["workplace_type"] == "remote"
        assert gh_intern["duration_months"] == [4]
        assert gh_intern["pay_min"] == 42.0

        assert "robotics" in by_title["Robotics Software Engineer & Perception"]["disciplines"]
        assert by_title["Product Designer"]["is_internship"] is False

        # Verify HTML tags/scripts stripped cleanly on persisted job descriptions
        ashby_infra = by_title["Staff Infrastructure Engineer"]
        ashby_detail = (await client.get(f"/api/v1/jobs/{ashby_infra['id']}")).json()
        assert "<script>" not in ashby_detail["raw_description"]
        assert "alert('x')" not in ashby_detail["raw_description"]
        assert "Own multi-region Kubernetes & observability." in ashby_detail["raw_description"]


async def test_ai_outage_preservation_and_retry_seam(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Seam 2: AI 503 outage preserves deterministic fields, keeps jobs retryable, and recovers."""

    def _failing_ai(payload: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("503 Service Unavailable: upstream AI endpoint down")

    router = _OfflineEdgeRouter(ai_handler=_failing_ai)
    router.install(monkeypatch)

    companies = _five_provider_companies()[:2]  # Greenhouse + Lever (6 jobs total)
    async with _app_session(tmp_path, companies) as (app, client):
        await _trigger_refresh_and_wait(app, client)

        first_jobs = (await client.get("/api/v1/jobs", params={"limit": 50})).json()
        assert first_jobs["total"] == 6
        by_title = {item["title"]: item for item in first_jobs["items"]}

        # Stage 2A decision fields persisted during Stage 2B outage; escalated intern stays FAILED
        gh_intern = by_title["Software Engineering Intern (Summer 2026)"]
        assert gh_intern["is_internship"] is True
        assert gh_intern["workplace_type"] == "remote"
        assert gh_intern["enrichment_status"] == EnrichmentStatus.FAILED.value

        gh_backend = by_title["Senior Backend Engineer & Distributed Systems"]
        assert gh_backend["is_internship"] is False
        assert gh_backend["enrichment_status"] == EnrichmentStatus.DONE.value

        lever_ml = by_title["Machine Learning Engineer"]
        assert lever_ml["is_internship"] is False
        assert lever_ml["enrichment_status"] == EnrichmentStatus.DONE.value

        retryable = await app.state.repository.get_retryable_enrichment_jobs(limit=50)
        assert len(retryable) == 1
        assert all(job.enrichment_status == EnrichmentStatus.FAILED for job in retryable)

        # Restore AI endpoint and re-run sync; jobs transition cleanly to "done" with zero dupes
        router.ai_handler = _OfflineEdgeRouter._default_ai_response
        await _trigger_refresh_and_wait(app, client)

        second_jobs = (await client.get("/api/v1/jobs", params={"limit": 50})).json()
        assert second_jobs["total"] == 6
        for item in second_jobs["items"]:
            assert item["enrichment_status"] == EnrichmentStatus.DONE.value

        second_by_title = {item["title"]: item for item in second_jobs["items"]}
        assert second_by_title["Software Engineering Intern (Summer 2026)"]["pay_min"] == 42.0

        assert await app.state.repository.get_retryable_enrichment_jobs(limit=50) == []


async def test_per_company_fault_isolation_seam(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Seam 3: One failing company logs status='failed' without blocking healthy companies."""
    router = _OfflineEdgeRouter()
    router.install(monkeypatch)

    companies = _five_provider_companies(include_failing=True)
    async with _app_session(tmp_path, companies) as (app, client):
        await _trigger_refresh_and_wait(app, client)

        runs_resp = await client.get("/api/v1/fetch-runs")
        assert runs_resp.status_code == 200
        runs = {run["company_id"]: run for run in runs_resp.json()}
        assert len(runs) == 6

        assert runs["broken_greenhouse"]["status"] == FetchRunStatus.FAILED.value
        assert runs["broken_greenhouse"]["jobs_found"] == 0
        assert runs["broken_greenhouse"]["new_jobs"] == 0
        assert "404 Not Found" in (runs["broken_greenhouse"]["error_message"] or "")

        for healthy_id in (
            "acme_greenhouse",
            "acme_lever",
            "acme_ashby",
            "acme_ultipro",
            "northstar_browser",
        ):
            assert runs[healthy_id]["status"] == FetchRunStatus.SUCCESS.value
            assert runs[healthy_id]["jobs_found"] == 3

        jobs_resp = await client.get("/api/v1/jobs", params={"limit": 50})
        assert jobs_resp.status_code == 200
        assert jobs_resp.json()["total"] == 15


async def test_deduplication_and_user_state_preservation_seam(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Seam 4: Repeated sync produces new_jobs==0 and preserves user is_saved & status."""
    router = _OfflineEdgeRouter()
    router.install(monkeypatch)

    async with _app_session(tmp_path, _five_provider_companies()) as (app, client):
        await _trigger_refresh_and_wait(app, client)

        initial_jobs = (await client.get("/api/v1/jobs", params={"limit": 50})).json()
        assert initial_jobs["total"] == 15
        target_job_id = initial_jobs["items"][0]["id"]

        patch_resp = await client.patch(
            f"/api/v1/jobs/{target_job_id}",
            json={"is_saved": True, "status": JobUserStatus.APPLIED.value},
        )
        assert patch_resp.status_code == 200
        assert patch_resp.json()["is_saved"] is True
        assert patch_resp.json()["status"] == JobUserStatus.APPLIED.value

        ai_calls_after_first_sync = router.ai_call_count

        # Second identical sync against the exact same fixtures
        await _trigger_refresh_and_wait(app, client)

        runs = (await client.get("/api/v1/fetch-runs", params={"limit": 50})).json()
        assert len(runs) == 10
        latest_five = runs[:5]
        for run in latest_five:
            assert run["status"] == FetchRunStatus.SUCCESS.value
            assert run["new_jobs"] == 0
            assert run["jobs_found"] == 3

        # Unchanged description_hash should not re-trigger AI enrichment
        assert router.ai_call_count == ai_calls_after_first_sync

        after_jobs = (await client.get("/api/v1/jobs", params={"limit": 50})).json()
        assert after_jobs["total"] == 15

        preserved = (await client.get(f"/api/v1/jobs/{target_job_id}")).json()
        assert preserved["is_saved"] is True
        assert preserved["status"] == JobUserStatus.APPLIED.value


async def test_fastapi_projection_filtering_pagination_and_detail_seam(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Seam 5: Combined SQL filters, pagination, list projection, and clean detail descriptions."""
    router = _OfflineEdgeRouter()
    router.install(monkeypatch)

    async with _app_session(tmp_path, _five_provider_companies()) as (app, client):
        await _trigger_refresh_and_wait(app, client)

        all_items = (await client.get("/api/v1/jobs", params={"limit": 50})).json()["items"]
        by_title = {item["title"]: item for item in all_items}

        # Mark one Greenhouse remote job as saved + applied to test combined filters
        gh_intern_id = by_title["Software Engineering Intern (Summer 2026)"]["id"]
        patch_resp = await client.patch(
            f"/api/v1/jobs/{gh_intern_id}",
            json={"is_saved": True, "status": JobUserStatus.APPLIED.value},
        )
        assert patch_resp.status_code == 200

        filtered_resp = await client.get(
            "/api/v1/jobs",
            params={
                "company_id": "acme_greenhouse",
                "workplace_types": ["remote"],
                "location": "Remote",
                "is_saved": True,
                "status": "applied",
                "limit": 10,
                "offset": 0,
            },
        )
        assert filtered_resp.status_code == 200
        filtered = filtered_resp.json()
        assert filtered["total"] == 1
        assert filtered["limit"] == 10
        assert filtered["offset"] == 0
        assert len(filtered["items"]) == 1
        assert filtered["items"][0]["id"] == gh_intern_id
        assert "raw_description" not in filtered["items"][0]

        # Pagination check over all 15 jobs
        page_resp = await client.get("/api/v1/jobs", params={"limit": 4, "offset": 4})
        assert page_resp.status_code == 200
        page = page_resp.json()
        assert page["total"] == 15
        assert page["limit"] == 4
        assert page["offset"] == 4
        assert len(page["items"]) == 4
        assert all("raw_description" not in item for item in page["items"])

        # Detail endpoint for Greenhouse: clean plain text, no raw HTML entities
        gh_backend_id = by_title["Senior Backend Engineer & Distributed Systems"]["id"]
        gh_detail = (await client.get(f"/api/v1/jobs/{gh_backend_id}")).json()
        assert "Build scalable Python & SQLite pipelines." in gh_detail["raw_description"]
        assert "&lt;" not in gh_detail["raw_description"]
        assert "&amp;" not in gh_detail["raw_description"]

        # Detail endpoint for UltiPro: extracted from CandidateOpportunityDetail, no Knockout noise
        ultipro_id = by_title["Senior Platform Engineer & Architect"]["id"]
        ultipro_detail = (await client.get(f"/api/v1/jobs/{ultipro_id}")).json()
        assert "Design resilient distributed services & cloud infrastructure." in (
            ultipro_detail["raw_description"]
        )
        assert "Zero-downtime deployments" in ultipro_detail["raw_description"]
        assert "window.__TRACKING__" not in ultipro_detail["raw_description"]
        assert "on : : # : ." not in ultipro_detail["raw_description"]
        assert "&amp;" not in ultipro_detail["raw_description"]

        # Detail endpoint for custom_browser: clean detail page text, no nav/script noise
        browser_id = by_title["Robotics Software Engineer & Perception"]["id"]
        browser_detail = (await client.get(f"/api/v1/jobs/{browser_id}")).json()
        assert "Join the Autonomy team to architect low-latency LiDAR & camera fusion." in (
            browser_detail["raw_description"]
        )
        assert "ROS2" in browser_detail["raw_description"]
        assert "Navigation Bar" not in browser_detail["raw_description"]
        assert "console.log" not in browser_detail["raw_description"]
        assert "&amp;" not in browser_detail["raw_description"]


async def test_concurrency_lock_sse_lifecycle_and_clean_lifespan_teardown_seam(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Seam 6: Single-flight 202/409 lock, live SSE lifecycle events, and clean lifespan exit."""
    gate = asyncio.Event()
    router = _OfflineEdgeRouter(gate=gate)
    router.install(monkeypatch)

    companies = _five_provider_companies()[:2]  # Greenhouse + Lever
    companies_path = _write_companies_yaml(tmp_path, companies)
    db_path = tmp_path / "sse_lifespan.db"
    settings = AppSettings(
        database_url=f"sqlite+aiosqlite:///{db_path}",
        companies_config_path=str(companies_path),
        settings_config_path=str(tmp_path / "nonexistent_settings.yaml"),
        frontend_dist_dir=str(tmp_path / "nonexistent_dist"),
        ai_api_key="test-offline-ai-key",
    )
    app = create_app(settings=settings)
    teardown_order: list[str] = []

    with warnings.catch_warnings(record=True) as caught_warnings:
        warnings.simplefilter("always", RuntimeWarning)

        async with app.router.lifespan_context(app):
            # Instrument teardown hooks while preserving real implementations
            orig_orchestrator_shutdown = app.state.orchestrator.shutdown
            orig_browser_close = app.state.browser_backend.close
            engine_cls = type(app.state.engine)
            orig_engine_dispose = engine_cls.dispose

            async def _tracked_orchestrator_shutdown() -> None:
                teardown_order.append("orchestrator.shutdown")
                await orig_orchestrator_shutdown()

            async def _tracked_browser_close() -> None:
                teardown_order.append("browser_backend.close")
                await orig_browser_close()

            async def _tracked_engine_dispose(self: Any, close: bool = True) -> None:
                teardown_order.append("engine.dispose")
                await orig_engine_dispose(self, close=close)

            app.state.decision_enricher._client = _E2EGenAIClient()
            app.state.orchestrator.shutdown = _tracked_orchestrator_shutdown
            app.state.browser_backend.close = _tracked_browser_close
            monkeypatch.setattr(engine_cls, "dispose", _tracked_engine_dispose)

            # Drive GET /api/v1/refresh/events directly through the real ASGI app
            sse_events: list[dict[str, Any]] = []
            sse_done = asyncio.Event()
            disconnect_event = asyncio.Event()
            response_started = asyncio.Event()
            response_headers: dict[bytes, bytes] = {}
            sse_buffer = ""

            async def _receive() -> dict[str, Any]:
                await disconnect_event.wait()
                return {"type": "http.disconnect"}

            async def _send(message: dict[str, Any]) -> None:
                nonlocal sse_buffer
                if message["type"] == "http.response.start":
                    assert message["status"] == 200
                    for k, v in message.get("headers", []):
                        response_headers[k.lower()] = v
                    response_started.set()
                elif message["type"] == "http.response.body":
                    chunk = message.get("body", b"").decode("utf-8")
                    sse_buffer += chunk
                    while "\n\n" in sse_buffer:
                        frame, sse_buffer = sse_buffer.split("\n\n", 1)
                        for line in frame.splitlines():
                            if line.startswith("data: "):
                                parsed = json.loads(line[len("data: ") :])
                                sse_events.append(parsed)
                                if parsed.get("type") == "run_finished":
                                    sse_done.set()

            sse_scope = {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": "GET",
                "scheme": "http",
                "path": "/api/v1/refresh/events",
                "raw_path": b"/api/v1/refresh/events",
                "query_string": b"",
                "headers": [(b"accept", b"text/event-stream")],
                "client": ("127.0.0.1", 12345),
                "server": ("test", 80),
            }
            sse_task = asyncio.create_task(app(sse_scope, _receive, _send))

            # Wait until SSE subscriber is registered on EventBus
            await asyncio.wait_for(response_started.wait(), timeout=2.0)
            for _ in range(50):
                if app.state.event_bus.subscriber_count == 1:
                    break
                await asyncio.sleep(0.01)
            assert app.state.event_bus.subscriber_count == 1
            assert b"text/event-stream" in response_headers.get(b"content-type", b"")

            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                resp1, resp2 = await asyncio.gather(
                    client.post("/api/v1/refresh"),
                    client.post("/api/v1/refresh"),
                )
                assert {resp1.status_code, resp2.status_code} == {202, 409}

                # Release the gate so fetchers + enrichment complete
                gate.set()
                await asyncio.wait_for(sse_done.wait(), timeout=5.0)
                bg_task = app.state.orchestrator.background_task
                if bg_task is not None:
                    await bg_task

            # Disconnect SSE client cleanly and confirm subscriber cleanup
            disconnect_event.set()
            await asyncio.wait_for(sse_task, timeout=2.0)
            assert app.state.event_bus.subscriber_count == 0

    event_types = [ev["type"] for ev in sse_events]
    assert event_types[0] == "run_started"
    assert event_types.count("company_started") == 2
    assert event_types.count("company_finished") == 2
    assert "enrichment_finished" in event_types
    assert event_types[-1] == "run_finished"

    assert teardown_order == [
        "orchestrator.shutdown",
        "browser_backend.close",
        "engine.dispose",
    ]
    assert app.state.orchestrator.background_task is None
    assert not app.state.orchestrator.is_running
    unawaited = [w for w in caught_warnings if "was never awaited" in str(w.message)]
    assert unawaited == []


async def test_per_company_schedule_and_single_company_refresh_seam(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Seam 7: Restart-aware per-company schedule metadata + targeted single-company refresh."""
    router = _OfflineEdgeRouter()
    router.install(monkeypatch)

    companies = [
        {
            "id": "acme_greenhouse",
            "name": "Acme Greenhouse",
            "careers_url": "https://boards.greenhouse.io/acme",
            "fetcher_type": "greenhouse",
            "config": {"board_token": "acme"},
            "enabled": True,
            "poll_interval_hours": 12,
        },
        {
            "id": "acme_lever",
            "name": "Acme Lever",
            "careers_url": "https://jobs.lever.co/acme",
            "fetcher_type": "lever",
            "config": {"site": "acme", "page_size": 2},
            "enabled": True,
            "poll_interval_hours": 4,
        },
        {
            "id": "acme_paused",
            "name": "Acme Paused",
            "careers_url": "https://jobs.ashbyhq.com/acme",
            "fetcher_type": "ashby",
            "config": {"job_board_name": "acme"},
            "enabled": False,
            "poll_interval_hours": 8,
        },
    ]

    db_path = tmp_path / "schedule_seam.db"
    db_url = f"sqlite+aiosqlite:///{db_path}"
    companies_path = _write_companies_yaml(tmp_path, companies)

    # Pre-seed SQLite FetchRun history for acme_greenhouse 2 hours ago before FastAPI lifespan
    seed_engine, seed_sessionmaker = create_engine_and_sessionmaker(db_url)
    await init_db(seed_engine)
    seed_repo = StorageRepository(seed_sessionmaker)
    await seed_repo.upsert_companies([CompanyConfig.model_validate(c) for c in companies])
    last_started = (datetime.now(UTC) - timedelta(hours=2)).replace(microsecond=0)
    await seed_repo.sync_fetch_outcome("acme_greenhouse", FetchOutcome(jobs=[]), last_started)
    await seed_engine.dispose()

    settings = AppSettings(
        database_url=db_url,
        companies_config_path=str(companies_path),
        settings_config_path=str(tmp_path / "nonexistent_settings.yaml"),
        frontend_dist_dir=str(tmp_path / "nonexistent_dist"),
        ai_api_key="test-offline-ai-key",
        default_poll_interval_hours=6,
    )
    app = create_app(settings=settings)

    async with app.router.lifespan_context(app):
        app.state.decision_enricher._client = _E2EGenAIClient()
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Verify restart-aware next_scheduled_run_at and effective poll_interval_hours
            companies_resp = await client.get("/api/v1/companies")
            assert companies_resp.status_code == 200
            by_id = {c["id"]: c for c in companies_resp.json()}

            gh = by_id["acme_greenhouse"]
            assert gh["poll_interval_hours"] == 12
            assert gh["next_scheduled_run_at"] is not None
            gh_next = datetime.fromisoformat(gh["next_scheduled_run_at"])
            expected_gh_next = last_started + timedelta(hours=12)
            assert abs((gh_next - expected_gh_next).total_seconds()) < 5

            lever = by_id["acme_lever"]
            assert lever["poll_interval_hours"] == 4
            assert lever["next_scheduled_run_at"] is not None

            paused = by_id["acme_paused"]
            assert paused["poll_interval_hours"] == 8
            assert paused["next_scheduled_run_at"] is None

            # 2. Trigger targeted single-company refresh for acme_lever only
            refresh_resp = await client.post(
                "/api/v1/refresh", params={"company_id": "acme_lever"}
            )
            assert refresh_resp.status_code == 202
            bg_task = app.state.orchestrator.background_task
            if bg_task is not None:
                await bg_task

            # acme_lever ran and ingested 3 jobs
            lever_runs = (
                await client.get("/api/v1/fetch-runs", params={"company_id": "acme_lever"})
            ).json()
            assert len(lever_runs) == 1
            assert lever_runs[0]["status"] == FetchRunStatus.SUCCESS.value
            assert lever_runs[0]["jobs_found"] == 3
            assert lever_runs[0]["new_jobs"] == 3

            # acme_greenhouse was NOT refreshed (still only the 1 pre-seeded FetchRun, 0 jobs)
            gh_runs = (
                await client.get("/api/v1/fetch-runs", params={"company_id": "acme_greenhouse"})
            ).json()
            assert len(gh_runs) == 1
            assert gh_runs[0]["jobs_found"] == 0

            lever_jobs = (
                await client.get("/api/v1/jobs", params={"company_id": "acme_lever"})
            ).json()
            gh_jobs = (
                await client.get("/api/v1/jobs", params={"company_id": "acme_greenhouse"})
            ).json()
            assert lever_jobs["total"] == 3
            assert gh_jobs["total"] == 0


async def test_v12_hybrid_decision_facets_and_expiry_lifecycle_seam(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Seam 7 (v1.2.0): Ashby fields -> DecisionEnricher + selective AI -> facets -> expiry."""
    from applygator.enricher.decision import DecisionEnricher

    ashby_postings: list[dict[str, Any]] = [
        {
            "id": "ashby-intern-paid",
            "title": "Robotics Firmware Intern (Winter 2027)",
            "location": "Waterloo, ON",
            "department": "Autonomy",
            "team": "Firmware",
            "employmentType": "Intern",
            "workplaceType": "Hybrid",
            "jobUrl": "https://jobs.ashbyhq.com/acme/ashby-intern-paid",
            "publishedAt": "2026-12-01T12:00:00Z",
            "descriptionHtml": "<p>Join our 4-month Winter 2027 robotics firmware co-op.</p>",
            "compensation": {
                "compensationTierSummary": "$45 - $52 / hr CAD",
                "summaryComponents": [
                    {
                        "compensationType": "Salary",
                        "interval": "1 HOUR",
                        "currencyCode": "CAD",
                        "minValue": 45,
                        "maxValue": 52,
                    }
                ],
            },
        },
        {
            "id": "ashby-intern-unpaid-text",
            "title": "Mechanical Design Co-op",
            "location": "Toronto, ON",
            "department": "Hardware",
            "employmentType": "Intern",
            "workplaceType": "OnSite",
            "jobUrl": "https://jobs.ashbyhq.com/acme/ashby-intern-unpaid-text",
            "publishedAt": "2026-12-01T12:00:00Z",
            "descriptionHtml": "<p>Competitive hourly pay discussed during interview.</p>",
        },
        {
            "id": "ashby-senior-ft",
            "title": "Staff Backend Engineer",
            "location": "Remote",
            "department": "Platform",
            "employmentType": "FullTime",
            "workplaceType": "Remote",
            "jobUrl": "https://jobs.ashbyhq.com/acme/ashby-senior-ft",
            "publishedAt": "2026-12-01T12:00:00Z",
            "descriptionHtml": "<p>Senior permanent backend engineering role.</p>",
        },
    ]

    router = _OfflineEdgeRouter()
    router._ashby_payload = {"jobs": list(ashby_postings)}
    router.install(monkeypatch)

    class _FakeDecisionsAPI:
        def __init__(self) -> None:
            self.calls: list[str] = []

        async def decide(
            self, *, model: str, contents: str, questions: list[dict[str, Any]]
        ) -> dict[str, Any]:
            self.calls.append(contents)
            if "Robotics Firmware Intern" in contents:
                return {
                    "answers": [
                        {"id": "is_internship", "probability": 0.94},
                        {"id": "term_winter_2027", "probability": 0.90},
                        {"id": "dur_4m", "probability": 0.88},
                        {"id": "disc_robotics", "probability": 0.85},
                        {"id": "disc_firmware", "probability": 0.92},
                        {"id": "workplace_type", "choice": "remote", "confidence": 0.95},
                        {"id": "mentions_pay", "probability": 0.80},
                        {"id": "mentions_specific_dates", "probability": 0.10},
                    ]
                }
            if "Mechanical Design Co-op" in contents:
                return {
                    "answers": [
                        {"id": "is_internship", "probability": 0.89},
                        {"id": "term_summer_2027", "probability": 0.72},
                        {"id": "dur_8m", "probability": 0.76},
                        {"id": "disc_mechanical", "probability": 0.90},
                        {"id": "workplace_type", "choice": "onsite", "confidence": 0.80},
                        {"id": "mentions_pay", "probability": 0.75},
                        {"id": "mentions_specific_dates", "probability": 0.10},
                    ]
                }
            return {
                "answers": [
                    {"id": "is_internship", "probability": 0.03},
                    {"id": "disc_software", "probability": 0.85},
                    {"id": "workplace_type", "choice": "remote", "confidence": 0.90},
                    {"id": "mentions_pay", "probability": 0.60},
                    {"id": "mentions_specific_dates", "probability": 0.10},
                ]
            }

    class _FakeGenAIClient:
        def __init__(self) -> None:
            self.decisions_api = _FakeDecisionsAPI()

            class _Aio:
                def __init__(self, decisions: _FakeDecisionsAPI) -> None:
                    self.decisions = decisions

            self.aio = _Aio(self.decisions_api)

    companies = [
        {
            "id": "acme_ashby",
            "name": "Acme Robotics (Ashby)",
            "careers_url": "https://jobs.ashbyhq.com/acme",
            "fetcher_type": "ashby",
            "size_tier": "51-200",
            "config": {"job_board_name": "acme"},
            "enabled": True,
            "poll_interval_hours": 6,
        }
    ]

    async with _app_session(
        tmp_path,
        companies,
        ai_api_key="test-offline-ai-key",
        db_name="v12_lifecycle_e2e.db",
    ) as (app, client):
        fake_genai = _FakeGenAIClient()
        mock_decision = DecisionEnricher(client=fake_genai)
        app.state.decision_enricher = mock_decision
        app.state.orchestrator._enrichment._decision = mock_decision

        # 1. Ingest Ashby postings + run hybrid 3-stage enrichment
        await _trigger_refresh_and_wait(app, client)

        # Stage 1 pre-gate fast-skips "Staff Backend Engineer" before DecisionEnricher
        assert len(fake_genai.decisions_api.calls) == 2
        # Selective Stage 2B escalation: ONLY "Mechanical Design Co-op"
        # (intern + mentions_pay + no ATS pay_min)
        assert router.ai_call_count == 1
        assert len(router.ai_requested_job_ids) == 1
        assert len(router.ai_requested_job_ids[0]) == 1

        # 2. Query GET /api/v1/jobs with combined v1.2.0 facets
        facet_resp = await client.get(
            "/api/v1/jobs",
            params=[
                ("is_internship", "true"),
                ("terms", "Winter 2027"),
                ("duration_months", "4"),
                ("disciplines", "firmware"),
                ("pay_min", "40"),
                ("size_tiers", "51-200"),
            ],
        )
        assert facet_resp.status_code == 200
        facet_body = facet_resp.json()
        assert facet_body["total"] == 1
        matched = facet_body["items"][0]
        assert matched["external_job_id"] == "ashby-intern-paid"
        assert matched["workplace_type"] == "hybrid"  # ATS value preserved over decision="remote"
        assert matched["pay_min"] == 45.0
        assert matched["pay_max"] == 52.0
        assert matched["internship_terms"] == ["Winter 2027"]
        assert matched["duration_months"] == [4]
        assert matched["disciplines"] == ["robotics", "firmware"]
        paid_job_id = matched["id"]

        # 3. Save + mark applied on ashby-intern-paid, then remove it for 2 consecutive syncs
        patch_resp = await client.patch(
            f"/api/v1/jobs/{paid_job_id}",
            json={"is_saved": True, "status": JobUserStatus.APPLIED.value},
        )
        assert patch_resp.status_code == 200

        router._ashby_payload = {"jobs": ashby_postings[1:]}  # ashby-intern-paid disappears

        # Miss #1: still active
        await _trigger_refresh_and_wait(app, client)
        after_miss_1 = (await client.get(f"/api/v1/jobs/{paid_job_id}")).json()
        assert after_miss_1["is_active"] is True
        assert after_miss_1["missed_sync_count"] == 1

        # Miss #2: flips is_active -> False while preserving Saved + Applied user state
        await _trigger_refresh_and_wait(app, client)
        after_miss_2 = (await client.get(f"/api/v1/jobs/{paid_job_id}")).json()
        assert after_miss_2["is_active"] is False
        assert after_miss_2["missed_sync_count"] == 2
        assert after_miss_2["is_saved"] is True
        assert after_miss_2["status"] == JobUserStatus.APPLIED.value

        # Default active listing hides it; expired listing returns it
        active_list = (await client.get("/api/v1/jobs")).json()
        assert paid_job_id not in {j["id"] for j in active_list["items"]}
        expired_list = (await client.get("/api/v1/jobs", params={"is_active": "false"})).json()
        assert [j["id"] for j in expired_list["items"]] == [paid_job_id]

