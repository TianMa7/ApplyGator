"""Offline API tests using FastAPI ASGITransport."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path

import pytest
from applygator.api.app import create_app
from applygator.core.browser import BrowserBackend
from applygator.core.config import AppSettings, CompanyConfig
from applygator.core.schemas import FetchOutcome, JobUserStatus, RawJob
from applygator.fetchers.ats.greenhouse import GreenhouseFetcher
from applygator.fetchers.base import BaseFetcher
from applygator.fetchers.custom.browser_listings import CustomBrowserFetcher
from applygator.fetchers.registry import (
    _FETCHER_REGISTRY,
    discover_fetchers,
    get_fetcher,
    list_fetchers,
)


async def test_health_and_openapi(api_client) -> None:
    client, _ = api_client
    resp = await client.get("/api/v1/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"

    schema_resp = await client.get("/openapi.json")
    assert schema_resp.status_code == 200
    assert "/api/v1/jobs" in schema_resp.json()["paths"]


async def test_jobs_list_detail_and_patch(api_client) -> None:
    client, repo = api_client
    await repo.sync_fetch_outcome(
        "acme",
        FetchOutcome(
            jobs=[
                RawJob(
                    external_job_id="a1",
                    canonical_url="https://acme.example.com/jobs/a1",
                    title="Backend Engineer",
                    raw_description="Python & SQLite",
                    location="Remote",
                ),
                RawJob(
                    external_job_id="a2",
                    canonical_url="https://acme.example.com/jobs/a2",
                    title="Frontend Engineer",
                    raw_description="React & TypeScript",
                    location="New York",
                ),
            ]
        ),
        datetime.now(UTC),
    )

    list_resp = await client.get("/api/v1/jobs", params={"search": "Backend"})
    assert list_resp.status_code == 200
    body = list_resp.json()
    assert body["total"] == 1
    job_id = body["items"][0]["id"]
    assert "raw_description" not in body["items"][0]

    detail_resp = await client.get(f"/api/v1/jobs/{job_id}")
    assert detail_resp.status_code == 200
    assert detail_resp.json()["raw_description"] == "Python & SQLite"

    patch_resp = await client.patch(
        f"/api/v1/jobs/{job_id}",
        json={"status": JobUserStatus.APPLIED.value, "is_saved": True},
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["status"] == "applied"
    assert patch_resp.json()["is_saved"] is True


async def test_concurrent_refresh_returns_202_and_409(
    api_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = api_client
    gate = asyncio.Event()

    class _GatedFetcher(BaseFetcher):
        async def fetch(self, company: CompanyConfig) -> FetchOutcome:
            await gate.wait()
            return FetchOutcome(jobs=[])

    monkeypatch.setitem(_FETCHER_REGISTRY, "greenhouse", _GatedFetcher)

    resp1, resp2 = await asyncio.gather(
        client.post("/api/v1/refresh"),
        client.post("/api/v1/refresh"),
    )
    assert {resp1.status_code, resp2.status_code} == {202, 409}

    # Release the gate and wait for the background task to finish and release the guard
    gate.set()
    await asyncio.sleep(0.05)

    resp3 = await client.post("/api/v1/refresh")
    assert resp3.status_code == 202
    await asyncio.sleep(0.05)


def test_discover_fetchers_registers_core_ats_adapters() -> None:
    discover_fetchers()
    registered = set(list_fetchers())
    assert {"greenhouse", "lever", "ashby"}.issubset(registered)


async def test_lifespan_shutdown_calls_orchestrator_shutdown(tmp_path: Path) -> None:
    db_path = tmp_path / "shutdown_test.db"
    companies_yaml = tmp_path / "companies.yaml"
    companies_yaml.write_text("companies: []\n", encoding="utf-8")
    settings = AppSettings(
        database_url=f"sqlite+aiosqlite:///{db_path}",
        companies_config_path=str(companies_yaml),
        frontend_dist_dir=str(tmp_path / "nonexistent_dist"),
    )
    app = create_app(settings=settings)
    shutdown_called = False

    async with app.router.lifespan_context(app):
        original_shutdown = app.state.orchestrator.shutdown

        async def _tracked_shutdown() -> None:
            nonlocal shutdown_called
            shutdown_called = True
            await original_shutdown()

        app.state.orchestrator.shutdown = _tracked_shutdown

    assert shutdown_called is True


def test_get_fetcher_injects_browser_backend_only_when_supported() -> None:
    class _DummyBrowserBackend(BrowserBackend):
        async def _fetch_html_impl(
            self,
            url: str,
            *,
            wait_for_selector: str | None = None,
            timeout_ms: int | None = None,
            wait_until: str | None = None,
        ) -> str:
            return "<html></html>"

    shared_backend = _DummyBrowserBackend(max_concurrency=1)

    custom_fetcher = get_fetcher("custom_browser", browser_backend=shared_backend)
    assert isinstance(custom_fetcher, CustomBrowserFetcher)
    assert custom_fetcher._browser_backend is shared_backend

    ats_fetcher = get_fetcher("greenhouse", browser_backend=shared_backend)
    assert isinstance(ats_fetcher, GreenhouseFetcher)


async def test_lifespan_teardown_order_closes_browser_between_orchestrator_and_engine(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "teardown_order.db"
    companies_yaml = tmp_path / "companies.yaml"
    companies_yaml.write_text("companies: []\n", encoding="utf-8")
    settings = AppSettings(
        database_url=f"sqlite+aiosqlite:///{db_path}",
        companies_config_path=str(companies_yaml),
        frontend_dist_dir=str(tmp_path / "nonexistent_dist"),
    )
    app = create_app(settings=settings)
    teardown_order: list[str] = []

    async with app.router.lifespan_context(app):
        assert app.state.browser_backend is not None
        assert app.state.orchestrator._browser_backend is app.state.browser_backend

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

        async def _tracked_engine_dispose(self, close: bool = True) -> None:
            teardown_order.append("engine.dispose")
            await orig_engine_dispose(self, close=close)

        app.state.orchestrator.shutdown = _tracked_orchestrator_shutdown
        app.state.browser_backend.close = _tracked_browser_close
        monkeypatch.setattr(engine_cls, "dispose", _tracked_engine_dispose)

    assert teardown_order == [
        "orchestrator.shutdown",
        "browser_backend.close",
        "engine.dispose",
    ]
