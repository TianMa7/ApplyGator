"""FastAPI dependency providers."""

from __future__ import annotations

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import Request

from applygator.core.config import AppSettings
from applygator.core.storage import StorageRepository
from applygator.runner import EventBus, SyncOrchestrator


def get_settings(request: Request) -> AppSettings:
    return request.app.state.settings  # type: ignore[no-any-return]


def get_repository(request: Request) -> StorageRepository:
    return request.app.state.repository  # type: ignore[no-any-return]


def get_orchestrator(request: Request) -> SyncOrchestrator:
    return request.app.state.orchestrator  # type: ignore[no-any-return]


def get_event_bus(request: Request) -> EventBus:
    return request.app.state.event_bus  # type: ignore[no-any-return]


def get_scheduler(request: Request) -> AsyncIOScheduler | None:
    return getattr(request.app.state, "scheduler", None)
