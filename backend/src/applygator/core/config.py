"""Application settings and company YAML configuration."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, SecretStr
from pydantic.fields import FieldInfo
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

CompanySizeTier = Literal["1-50", "51-200", "201-1000", "1000+"]


def unwrap_secret(value: SecretStr | str | None) -> str | None:
    """Safely extract raw string from a SecretStr (or plain str) if present."""
    if value is None:
        return None
    if isinstance(value, SecretStr):
        return value.get_secret_value()
    return value


class CompanyConfig(BaseModel):
    """Configuration for a monitored company career page."""

    id: str
    name: str
    careers_url: str
    fetcher_type: str
    config: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True
    poll_interval_hours: int = 6
    size_tier: CompanySizeTier | None = None


class _YamlSettingsSource(PydanticBaseSettingsSource):
    """Load non-secret default settings from config/settings.yaml when present."""

    def __init__(
        self,
        settings_cls: type[BaseSettings],
        init_kwargs: dict[str, Any],
    ) -> None:
        super().__init__(settings_cls)
        self._init_kwargs = init_kwargs
        self._data: dict[str, Any] | None = None

    def _load(self) -> dict[str, Any]:
        if self._data is not None:
            return self._data
        raw_path = (
            self._init_kwargs.get("settings_config_path")
            or os.environ.get("APPLYGATOR_SETTINGS_CONFIG_PATH")
            or "config/settings.yaml"
        )
        path = Path(str(raw_path))
        if not path.is_file():
            self._data = {}
            return self._data
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
        self._data = loaded if isinstance(loaded, dict) else {}
        return self._data

    def get_field_value(
        self, field: FieldInfo, field_name: str
    ) -> tuple[Any, str, bool]:
        data = self._load()
        return data.get(field_name), field_name, False

    def __call__(self) -> dict[str, Any]:
        return dict(self._load())


class AppSettings(BaseSettings):
    """Runtime settings loaded from env vars, .env, and optional settings.yaml."""

    model_config = SettingsConfigDict(
        env_prefix="APPLYGATOR_",
        env_file=".env",
        extra="ignore",
    )

    database_url: str = "sqlite+aiosqlite:///data/applygator.db"
    companies_config_path: str = "config/companies.yaml"
    settings_config_path: str = "config/settings.yaml"
    default_poll_interval_hours: int = 6
    browser_concurrency: int = 2
    api_token: SecretStr | None = None
    ai_api_key: SecretStr | None = None
    ai_base_url: str = "https://api.openai.com/v1"
    ai_model: str = "gpt-4o-mini"
    ai_batch_size: int = 20
    ai_rpm: float = 0.0
    gemini_api_key: SecretStr | None = None
    decision_model: str = "gemini-decision-1"
    decision_rpm: float = 0.0
    internship_probability_threshold: float = 0.25
    anomaly_drop_threshold: float = 0.8
    anomaly_min_active_jobs: int = 5
    expiration_missed_runs: int = 2
    frontend_dist_dir: str = "frontend/dist"

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        init_kwargs: dict[str, Any] = getattr(init_settings, "init_kwargs", {})
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            _YamlSettingsSource(settings_cls, init_kwargs),
            file_secret_settings,
        )


def load_companies_config(path: Path) -> list[CompanyConfig]:
    """Load company configurations from YAML; return an empty list if missing."""
    if not path.exists():
        return []
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not raw:
        return []
    entries = raw.get("companies", []) if isinstance(raw, dict) else raw
    return [CompanyConfig.model_validate(item) for item in entries]
