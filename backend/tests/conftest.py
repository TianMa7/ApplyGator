"""Shared offline pytest fixtures for ApplyGator."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from applygator.api.app import create_app
from applygator.core.config import AppSettings, CompanyConfig
from applygator.core.storage import (
    StorageRepository,
    create_engine_and_sessionmaker,
    init_db,
)
from applygator.enricher import DecisionEnricher
from httpx import ASGITransport, AsyncClient


class _StubDecisionsAPI:
    async def create(
        self,
        *,
        model: str,
        input: str,
        questions: dict[str, object],
    ) -> dict[str, object]:
        lowered = input.lower()
        is_intern = 0.90 if ("intern" in lowered or "co-op" in lowered) else 0.05
        return {
            "answers": {
                "is_internship": {"probability": is_intern},
                "workplace_type": {"choice": "unknown", "confidence": 0.50},
            }
        }


class _StubGenAIClient:
    def __init__(self) -> None:
        class _Aio:
            decisions = _StubDecisionsAPI()

        self.aio = _Aio()


def make_stub_decision_enricher() -> DecisionEnricher:
    """Return an offline DecisionEnricher backed by an in-memory stub client."""
    return DecisionEnricher(client=_StubGenAIClient())


@pytest.fixture(autouse=True)
def _isolate_local_env_and_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Prevent offline pytest runs from reading local .env or config/settings.yaml."""
    monkeypatch.setitem(AppSettings.model_config, "env_file", None)
    monkeypatch.setenv(
        "APPLYGATOR_SETTINGS_CONFIG_PATH",
        str(tmp_path / "nonexistent_settings.yaml"),
    )
    for key in list(os.environ):
        if key.startswith("APPLYGATOR_") and key != "APPLYGATOR_SETTINGS_CONFIG_PATH":
            monkeypatch.delenv(key, raising=False)


@pytest.fixture
async def repo_and_engine(tmp_path: Path):
    """Provide an isolated SQLite WAL database and StorageRepository."""
    db_path = tmp_path / "test.db"
    engine, sessionmaker = create_engine_and_sessionmaker(f"sqlite+aiosqlite:///{db_path}")
    await init_db(engine)
    repo = StorageRepository(sessionmaker)
    await repo.upsert_companies(
        [
            CompanyConfig(
                id="acme",
                name="Acme Corp",
                careers_url="https://acme.example.com/careers",
                fetcher_type="greenhouse",
            )
        ]
    )
    try:
        yield repo, engine
    finally:
        await engine.dispose()


@pytest.fixture
async def api_client(tmp_path: Path) -> AsyncIterator[tuple[AsyncClient, StorageRepository]]:
    """Provide an AsyncClient wired to a FastAPI app with isolated temp storage."""
    db_path = tmp_path / "api_test.db"
    companies_yaml = tmp_path / "companies.yaml"
    companies_yaml.write_text(
        """companies:
  - id: acme
    name: Acme Corp
    careers_url: https://acme.example.com/careers
    fetcher_type: greenhouse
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
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield client, app.state.repository
