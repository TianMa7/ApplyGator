"""Offline unit tests for AppSettings YAML loading and env precedence."""

from __future__ import annotations

from pathlib import Path

import pytest
from applygator.core.config import AppSettings


def test_settings_loads_from_yaml_and_env_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings_yaml = tmp_path / "settings.yaml"
    settings_yaml.write_text(
        """default_poll_interval_hours: 12
browser_concurrency: 4
ai_model: "claude-3-5-haiku"
ai_batch_size: 35
""",
        encoding="utf-8",
    )

    monkeypatch.setenv("APPLYGATOR_AI_MODEL", "gpt-4o")
    settings = AppSettings(settings_config_path=str(settings_yaml))

    assert settings.default_poll_interval_hours == 12
    assert settings.browser_concurrency == 4
    assert settings.ai_batch_size == 35
    # Env var takes precedence over settings.yaml
    assert settings.ai_model == "gpt-4o"
