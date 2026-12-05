"""FastAPI application factory, lifespan management, and static SPA mount."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, FastAPI
from fastapi.staticfiles import StaticFiles

from applygator import __version__
from applygator.api.routes import companies, health, jobs, refresh
from applygator.core.browser import PlaywrightBrowserBackend
from applygator.core.config import AppSettings, load_companies_config
from applygator.core.storage import (
    StorageRepository,
    create_engine_and_sessionmaker,
    init_db,
)
from applygator.enricher import AIEnricher, DecisionEnricher, EnrichmentPipeline
from applygator.runner import EventBus, SyncOrchestrator, create_scheduler


def create_app(settings: AppSettings | None = None) -> FastAPI:
    """Create and configure the ApplyGator FastAPI application."""
    app_settings = settings or AppSettings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine, sessionmaker = create_engine_and_sessionmaker(app_settings.database_url)
        await init_db(engine)

        repo = StorageRepository(sessionmaker)
        companies_path = Path(app_settings.companies_config_path)
        configured = load_companies_config(companies_path)
        await repo.upsert_companies(configured)

        ai_enricher = AIEnricher(
            api_key=app_settings.ai_api_key,
            model=app_settings.ai_model,
            base_url=app_settings.ai_base_url,
            rpm=app_settings.ai_rpm,
        )
        decision_enricher = DecisionEnricher(
            api_key=app_settings.gemini_api_key,
            model=app_settings.decision_model,
            internship_threshold=app_settings.internship_probability_threshold,
            rpm=app_settings.decision_rpm,
        )
        pipeline = EnrichmentPipeline(
            repository=repo,
            ai_enricher=ai_enricher,
            batch_size=app_settings.ai_batch_size,
            decision_enricher=decision_enricher,
        )
        event_bus = EventBus()
        browser_backend = PlaywrightBrowserBackend(
            max_concurrency=app_settings.browser_concurrency,
        )
        orchestrator = SyncOrchestrator(
            repository=repo,
            enrichment=pipeline,
            settings=app_settings,
            event_bus=event_bus,
            browser_backend=browser_backend,
            companies_provider=lambda: load_companies_config(companies_path),
        )

        last_run_times = await repo.get_latest_fetch_run_times()
        scheduler = create_scheduler(
            orchestrator=orchestrator,
            companies_provider=lambda: load_companies_config(companies_path),
            interval_hours=app_settings.default_poll_interval_hours,
            last_run_times=last_run_times,
        )
        scheduler.start()

        app.state.settings = app_settings
        app.state.engine = engine
        app.state.repository = repo
        app.state.decision_enricher = decision_enricher
        app.state.browser_backend = browser_backend
        app.state.orchestrator = orchestrator
        app.state.event_bus = event_bus
        app.state.scheduler = scheduler

        try:
            yield
        finally:
            scheduler.shutdown(wait=False)
            await orchestrator.shutdown()
            await browser_backend.close()
            await engine.dispose()

    app = FastAPI(
        title="ApplyGator",
        version=__version__,
        lifespan=lifespan,
    )

    api_v1 = APIRouter(prefix="/api/v1")
    api_v1.include_router(health.router)
    api_v1.include_router(companies.router)
    api_v1.include_router(jobs.router)
    api_v1.include_router(refresh.router)
    app.include_router(api_v1)

    dist_dir = Path(app_settings.frontend_dist_dir)
    if dist_dir.is_dir():
        app.mount("/", StaticFiles(directory=str(dist_dir), html=True), name="spa")

    return app
