"""FastAPI application factory, lifespan management, and static SPA mount."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from applygator import __version__
from applygator.api.routes import auth, companies, health, jobs, refresh
from applygator.core.browser import PlaywrightBrowserBackend
from applygator.core.config import AppSettings, load_companies_config, unwrap_secret
from applygator.core.storage import (
    StorageRepository,
    create_engine_and_sessionmaker,
    init_db,
)
from applygator.enricher import AIEnricher, DecisionEnricher, EnrichmentPipeline
from applygator.runner import EventBus, SyncOrchestrator, create_scheduler

_SECURITY_HEADERS: tuple[tuple[str, str], ...] = (
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "no-referrer"),
    (
        "Content-Security-Policy",
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'",
    ),
)

_AUTH_EXEMPT_PATHS: frozenset[str] = frozenset(
    {
        "/api/v1/health",
        "/api/v1/auth/status",
        "/api/v1/auth/session",
    }
)


class SecurityHeadersMiddleware:
    """Pure ASGI middleware that attaches standard security headers to all HTTP responses."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def _send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for key, value in _SECURITY_HEADERS:
                    headers.setdefault(key, value)
            await send(message)

        await self.app(scope, receive, _send_with_headers)


class ApiTokenAuthMiddleware:
    """Pure ASGI middleware enforcing optional APPLYGATOR_API_TOKEN on /api/v1/*."""

    def __init__(self, app: ASGIApp, *, settings: AppSettings) -> None:
        self.app = app
        self._settings = settings

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        app_obj = scope.get("app")
        state = getattr(app_obj, "state", None)
        current_settings: AppSettings = getattr(state, "settings", self._settings)
        configured_token = unwrap_secret(current_settings.api_token)
        if not configured_token:
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        if (path == "/api/v1" or path.startswith("/api/v1/")) and path not in _AUTH_EXEMPT_PATHS:
            request = Request(scope)
            if not auth.is_request_authenticated(request, configured_token):
                response = JSONResponse(
                    status_code=401,
                    content={"detail": "Authentication required"},
                )
                await response(scope, receive, send)
                return

        await self.app(scope, receive, send)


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
            api_key=unwrap_secret(app_settings.ai_api_key),
            model=app_settings.ai_model,
            base_url=app_settings.ai_base_url,
            rpm=app_settings.ai_rpm,
        )
        decision_enricher = DecisionEnricher(
            api_key=unwrap_secret(app_settings.gemini_api_key),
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

    # Register auth middleware inside security headers middleware so even 401s get security headers.
    app.add_middleware(ApiTokenAuthMiddleware, settings=app_settings)
    app.add_middleware(SecurityHeadersMiddleware)

    api_v1 = APIRouter(prefix="/api/v1")
    api_v1.include_router(health.router)
    api_v1.include_router(auth.router)
    api_v1.include_router(companies.router)
    api_v1.include_router(jobs.router)
    api_v1.include_router(refresh.router)
    app.include_router(api_v1)

    dist_dir = Path(app_settings.frontend_dist_dir)
    if dist_dir.is_dir():
        app.mount("/", StaticFiles(directory=str(dist_dir), html=True), name="spa")

    return app
