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


async def test_lifespan_attaches_scheduler_seeds_from_fetch_runs_and_preserves_teardown_order(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import timedelta

    from applygator.core.storage import (
        StorageRepository,
        create_engine_and_sessionmaker,
        init_db,
    )
    from applygator.runner import get_next_run_times

    db_path = tmp_path / "scheduler_lifespan.db"
    db_url = f"sqlite+aiosqlite:///{db_path}"
    companies_yaml = tmp_path / "companies.yaml"
    companies_yaml.write_text(
        """companies:
  - id: acme
    name: Acme Corp
    careers_url: https://acme.example.com/careers
    fetcher_type: greenhouse
    enabled: true
    poll_interval_hours: 6
""",
        encoding="utf-8",
    )

    # Pre-seed SQLite with a recent FetchRun 1 hour ago so next_run_time is ~5 hours in the future.
    seed_engine, seed_sessionmaker = create_engine_and_sessionmaker(db_url)
    await init_db(seed_engine)
    seed_repo = StorageRepository(seed_sessionmaker)
    await seed_repo.upsert_companies(
        [
            CompanyConfig(
                id="acme",
                name="Acme Corp",
                careers_url="https://acme.example.com/careers",
                fetcher_type="greenhouse",
                enabled=True,
                poll_interval_hours=6,
            )
        ]
    )
    last_started = (datetime.now(UTC) - timedelta(hours=1)).replace(microsecond=0)
    await seed_repo.sync_fetch_outcome("acme", FetchOutcome(jobs=[]), last_started)
    await seed_engine.dispose()

    settings = AppSettings(
        database_url=db_url,
        companies_config_path=str(companies_yaml),
        frontend_dist_dir=str(tmp_path / "nonexistent_dist"),
    )
    app = create_app(settings=settings)
    teardown_order: list[str] = []

    async with app.router.lifespan_context(app):
        assert app.state.scheduler is not None
        next_runs = get_next_run_times(app.state.scheduler)
        assert "acme" in next_runs
        assert next_runs["acme"] is not None
        expected_next = last_started + timedelta(hours=6)
        assert abs((next_runs["acme"] - expected_next).total_seconds()) < 5

        orig_scheduler_shutdown = app.state.scheduler.shutdown
        orig_orchestrator_shutdown = app.state.orchestrator.shutdown
        orig_browser_close = app.state.browser_backend.close
        engine_cls = type(app.state.engine)
        orig_engine_dispose = engine_cls.dispose

        def _tracked_scheduler_shutdown(wait: bool = True) -> None:
            teardown_order.append("scheduler.shutdown")
            orig_scheduler_shutdown(wait=wait)

        async def _tracked_orchestrator_shutdown() -> None:
            teardown_order.append("orchestrator.shutdown")
            await orig_orchestrator_shutdown()

        async def _tracked_browser_close() -> None:
            teardown_order.append("browser_backend.close")
            await orig_browser_close()

        async def _tracked_engine_dispose(self, close: bool = True) -> None:
            teardown_order.append("engine.dispose")
            await orig_engine_dispose(self, close=close)

        app.state.scheduler.shutdown = _tracked_scheduler_shutdown
        app.state.orchestrator.shutdown = _tracked_orchestrator_shutdown
        app.state.browser_backend.close = _tracked_browser_close
        monkeypatch.setattr(engine_cls, "dispose", _tracked_engine_dispose)

    assert teardown_order == [
        "scheduler.shutdown",
        "orchestrator.shutdown",
        "browser_backend.close",
        "engine.dispose",
    ]


async def test_single_company_refresh_valid_unknown_and_conflict(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from httpx import ASGITransport, AsyncClient

    db_path = tmp_path / "single_refresh.db"
    companies_yaml = tmp_path / "companies.yaml"
    companies_yaml.write_text(
        """companies:
  - id: acme
    name: Acme Corp
    careers_url: https://acme.example.com/careers
    fetcher_type: greenhouse
    enabled: true
    poll_interval_hours: 4
  - id: globex
    name: Globex Corp
    careers_url: https://globex.example.com/careers
    fetcher_type: greenhouse
    enabled: true
    poll_interval_hours: 12
""",
        encoding="utf-8",
    )

    gate = asyncio.Event()
    fetched_ids: list[str] = []

    class _TrackingFetcher(BaseFetcher):
        def __init__(self) -> None:
            pass

        async def fetch(self, company: CompanyConfig) -> FetchOutcome:
            fetched_ids.append(company.id)
            await gate.wait()
            return FetchOutcome(jobs=[])

    monkeypatch.setitem(_FETCHER_REGISTRY, "greenhouse", _TrackingFetcher)

    settings = AppSettings(
        database_url=f"sqlite+aiosqlite:///{db_path}",
        companies_config_path=str(companies_yaml),
        frontend_dist_dir=str(tmp_path / "nonexistent_dist"),
    )
    app = create_app(settings=settings)

    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # Unknown company_id returns 404
            unknown_resp = await client.post("/api/v1/refresh", params={"company_id": "nope"})
            assert unknown_resp.status_code == 404

            # Concurrent single-company requests return 202 and 409
            resp1, resp2 = await asyncio.gather(
                client.post("/api/v1/refresh", params={"company_id": "acme"}),
                client.post("/api/v1/refresh", params={"company_id": "globex"}),
            )
            assert {resp1.status_code, resp2.status_code} == {202, 409}

            gate.set()
            bg_task = app.state.orchestrator.background_task
            if bg_task is not None:
                await bg_task

            # Only one company ran (whichever won the single-flight lock)
            assert len(fetched_ids) == 1


async def test_companies_endpoint_exposes_schedule_metadata(tmp_path: Path) -> None:
    from httpx import ASGITransport, AsyncClient

    db_path = tmp_path / "companies_schedule.db"
    companies_yaml = tmp_path / "companies.yaml"
    companies_yaml.write_text(
        """companies:
  - id: acme_enabled
    name: Acme Enabled
    careers_url: https://acme.example.com/careers
    fetcher_type: greenhouse
    enabled: true
    poll_interval_hours: 12
  - id: acme_disabled
    name: Acme Disabled
    careers_url: https://disabled.example.com/careers
    fetcher_type: greenhouse
    enabled: false
    poll_interval_hours: 8
""",
        encoding="utf-8",
    )
    settings = AppSettings(
        database_url=f"sqlite+aiosqlite:///{db_path}",
        companies_config_path=str(companies_yaml),
        frontend_dist_dir=str(tmp_path / "nonexistent_dist"),
        default_poll_interval_hours=6,
    )
    app = create_app(settings=settings)

    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.get("/api/v1/companies")
            assert resp.status_code == 200
            by_id = {c["id"]: c for c in resp.json()}

            enabled_co = by_id["acme_enabled"]
            assert enabled_co["poll_interval_hours"] == 12
            assert enabled_co["next_scheduled_run_at"] is not None
            parsed_next = datetime.fromisoformat(enabled_co["next_scheduled_run_at"])
            assert parsed_next.tzinfo is not None

            disabled_co = by_id["acme_disabled"]
            assert disabled_co["poll_interval_hours"] == 8
            assert disabled_co["next_scheduled_run_at"] is None

            # Graceful fallback when scheduler is unavailable
            orig_scheduler = app.state.scheduler
            app.state.scheduler = None
            try:
                no_sched_resp = await client.get("/api/v1/companies")
                assert no_sched_resp.status_code == 200
                for item in no_sched_resp.json():
                    assert item["next_scheduled_run_at"] is None
            finally:
                app.state.scheduler = orig_scheduler


async def test_create_app_wires_decision_enricher_and_fails_fast_without_key(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "decision_wiring.db"
    companies_yaml = tmp_path / "companies.yaml"
    companies_yaml.write_text("companies: []\n", encoding="utf-8")

    # 1. When GEMINI_API_KEY is unset, DecisionEnricher raises directly on evaluate()
    settings_disabled = AppSettings(
        database_url=f"sqlite+aiosqlite:///{db_path}",
        companies_config_path=str(companies_yaml),
        frontend_dist_dir=str(tmp_path / "nonexistent_dist"),
        gemini_api_key=None,
    )
    app_disabled = create_app(settings=settings_disabled)
    async with app_disabled.router.lifespan_context(app_disabled):
        assert app_disabled.state.orchestrator._enrichment._decision is (
            app_disabled.state.decision_enricher
        )
        with pytest.raises(RuntimeError, match="APPLYGATOR_GEMINI_API_KEY"):
            await app_disabled.state.decision_enricher.evaluate(
                title="Intern", raw_description="Details"
            )

    # 2. Wire configured Gemini settings into DecisionEnricher
    settings_configured = AppSettings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'decision_wiring_cfg.db'}",
        companies_config_path=str(companies_yaml),
        frontend_dist_dir=str(tmp_path / "nonexistent_dist"),
        gemini_api_key="gm-test-key",
        decision_model="gemini-decision-1",
        internship_probability_threshold=0.30,
    )
    app_configured = create_app(settings=settings_configured)
    async with app_configured.router.lifespan_context(app_configured):
        de = app_configured.state.decision_enricher
        assert de._api_key == "gm-test-key"
        assert de._model == "gemini-decision-1"
        assert de._internship_threshold == pytest.approx(0.30)
        assert app_configured.state.orchestrator._enrichment._decision is de


async def test_jobs_multifacet_filters_and_company_size_tier(tmp_path: Path) -> None:
    from httpx import ASGITransport, AsyncClient

    db_path = tmp_path / "multifacet_api.db"
    companies_yaml = tmp_path / "companies.yaml"
    companies_yaml.write_text(
        """companies:
  - id: startup_co
    name: Startup Robotics
    careers_url: https://startup.example.com/careers
    fetcher_type: greenhouse
    size_tier: "1-50"
    enabled: true
  - id: big_co
    name: BigCorp Systems
    careers_url: https://big.example.com/careers
    fetcher_type: greenhouse
    size_tier: "1000+"
    enabled: true
""",
        encoding="utf-8",
    )
    settings = AppSettings(
        database_url=f"sqlite+aiosqlite:///{db_path}",
        companies_config_path=str(companies_yaml),
        frontend_dist_dir=str(tmp_path / "nonexistent_dist"),
    )
    app = create_app(settings=settings)

    async with app.router.lifespan_context(app):
        repo = app.state.repository
        now = datetime.now(UTC)

        await repo.sync_fetch_outcome(
            "startup_co",
            FetchOutcome(
                jobs=[
                    RawJob(
                        external_job_id="s1",
                        canonical_url="https://startup.example.com/jobs/s1",
                        title="Robotics Firmware Intern",
                        raw_description="Winter 2027 4-month co-op",
                        workplace_type="hybrid",
                        pay_min=45.0,
                        pay_max=50.0,
                        pay_currency="CAD",
                        pay_period="hour",
                    ),
                    RawJob(
                        external_job_id="s2",
                        canonical_url="https://startup.example.com/jobs/s2",
                        title="Expired Mechanical Intern",
                        raw_description="Old listing",
                        workplace_type="onsite",
                    ),
                ]
            ),
            now,
        )
        # Expire s2 via 2 consecutive misses
        for _ in range(2):
            await repo.sync_fetch_outcome(
                "startup_co",
                FetchOutcome(
                    jobs=[
                        RawJob(
                            external_job_id="s1",
                            canonical_url="https://startup.example.com/jobs/s1",
                            title="Robotics Firmware Intern",
                            raw_description="Winter 2027 4-month co-op",
                            workplace_type="hybrid",
                            pay_min=45.0,
                            pay_max=50.0,
                            pay_currency="CAD",
                            pay_period="hour",
                        )
                    ]
                ),
                now,
            )

        await repo.sync_fetch_outcome(
            "big_co",
            FetchOutcome(
                jobs=[
                    RawJob(
                        external_job_id="b1",
                        canonical_url="https://big.example.com/jobs/b1",
                        title="Senior Software Engineer",
                        raw_description="Full-time role",
                        workplace_type="remote",
                        pay_min=160000.0,
                        pay_max=190000.0,
                        pay_currency="USD",
                        pay_period="year",
                    ),
                ]
            ),
            now,
        )

        all_listed = await repo.list_jobs(is_active=None)
        by_ext = {j.external_job_id: j.id for j in all_listed.items}

        await repo.apply_decision_enrichment(
            by_ext["s1"],
            is_internship=True,
            internship_probability=0.91,
            internship_terms=["Winter 2027", "Summer 2027"],
            duration_months=[4, 8],
            disciplines=["robotics", "firmware"],
            country="CA",
            us_citizen_required=False,
            decision_model_version="gemini-decision-1",
        )
        await repo.apply_decision_enrichment(
            by_ext["b1"],
            is_internship=False,
            internship_probability=0.04,
            internship_terms=[],
            duration_months=[],
            disciplines=["software"],
            country="US",
            us_citizen_required=True,
            decision_model_version="gemini-decision-1",
        )

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # Companies endpoint exposes size_tier
            co_resp = await client.get("/api/v1/companies")
            assert co_resp.status_code == 200
            co_map = {c["id"]: c for c in co_resp.json()}
            assert co_map["startup_co"]["size_tier"] == "1-50"
            assert co_map["big_co"]["size_tier"] == "1000+"

            # Default is_active=true hides expired s2
            active_resp = await client.get("/api/v1/jobs")
            assert active_resp.status_code == 200
            assert {j["external_job_id"] for j in active_resp.json()["items"]} == {"s1", "b1"}

            # is_active=false returns expired only
            exp_resp = await client.get("/api/v1/jobs", params={"is_active": "false"})
            assert exp_resp.status_code == 200
            assert [j["external_job_id"] for j in exp_resp.json()["items"]] == ["s2"]

            # include_expired=true returns all 3
            all_resp = await client.get("/api/v1/jobs", params={"include_expired": "true"})
            assert all_resp.status_code == 200
            assert all_resp.json()["total"] == 3

            # Combined multi-facet query matches s1 only
            facet_resp = await client.get(
                "/api/v1/jobs",
                params=[
                    ("is_internship", "true"),
                    ("min_internship_probability", "0.80"),
                    ("terms", "Winter 2027"),
                    ("duration_months", "4"),
                    ("disciplines", "firmware"),
                    ("workplace_types", "hybrid"),
                    ("countries", "CA"),
                    ("exclude_us_citizen_required", "true"),
                    ("pay_min", "40"),
                    ("pay_period", "hour"),
                    ("size_tiers", "1-50"),
                ],
            )
            assert facet_resp.status_code == 200
            assert [j["external_job_id"] for j in facet_resp.json()["items"]] == ["s1"]
            assert facet_resp.json()["items"][0]["country"] == "CA"
            assert facet_resp.json()["items"][0]["us_citizen_required"] is False

            # Explicit us_citizen_required=true matches b1 only
            us_cit_resp = await client.get(
                "/api/v1/jobs",
                params=[("us_citizen_required", "true")],
            )
            assert us_cit_resp.status_code == 200
            assert [j["external_job_id"] for j in us_cit_resp.json()["items"]] == ["b1"]
            assert us_cit_resp.json()["items"][0]["country"] == "US"
            assert us_cit_resp.json()["items"][0]["us_citizen_required"] is True

            # Zero-matching size_tier must return empty (NOT all jobs)
            empty_tier = await client.get(
                "/api/v1/jobs",
                params=[("size_tiers", "51-200")],
            )
            assert empty_tier.status_code == 200
            assert empty_tier.json()["total"] == 0
            assert empty_tier.json()["items"] == []

            # Intersection of company_id + non-matching size_tier returns empty
            inter_resp = await client.get(
                "/api/v1/jobs",
                params=[("company_id", "big_co"), ("size_tiers", "1-50")],
            )
            assert inter_resp.status_code == 200
            assert inter_resp.json()["total"] == 0


