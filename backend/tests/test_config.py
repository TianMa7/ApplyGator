"""Offline unit tests for AppSettings YAML loading and env precedence."""

from __future__ import annotations

from pathlib import Path

import pytest
from applygator.core.config import AppSettings, CompanyConfig, load_companies_config
from pydantic import ValidationError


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
    settings = AppSettings(_env_file=None, settings_config_path=str(settings_yaml))  # type: ignore[call-arg]

    assert settings.default_poll_interval_hours == 12
    assert settings.browser_concurrency == 4
    assert settings.ai_batch_size == 35
    # Env var takes precedence over settings.yaml
    assert settings.ai_model == "gpt-4o"


def test_decision_settings_defaults_and_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty_yaml = tmp_path / "empty_settings.yaml"
    empty_yaml.write_text("", encoding="utf-8")

    defaults = AppSettings(_env_file=None, settings_config_path=str(empty_yaml))  # type: ignore[call-arg]
    assert defaults.gemini_api_key is None
    assert defaults.decision_model == "gemini-decision-1"
    assert defaults.internship_probability_threshold == 0.25
    assert defaults.ai_base_url == "https://api.openai.com/v1"
    assert defaults.ai_rpm == 0.0
    assert defaults.decision_rpm == 0.0

    monkeypatch.setenv("APPLYGATOR_GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setenv("APPLYGATOR_DECISION_MODEL", "gemini-decision-2")
    monkeypatch.setenv("APPLYGATOR_INTERNSHIP_PROBABILITY_THRESHOLD", "0.4")
    monkeypatch.setenv(
        "APPLYGATOR_AI_BASE_URL",
        "https://generativelanguage.googleapis.com/v1beta/openai",
    )
    monkeypatch.setenv("APPLYGATOR_AI_RPM", "12")
    monkeypatch.setenv("APPLYGATOR_DECISION_RPM", "15")

    overridden = AppSettings(_env_file=None, settings_config_path=str(empty_yaml))  # type: ignore[call-arg]
    assert overridden.gemini_api_key is not None
    assert overridden.gemini_api_key.get_secret_value() == "test-gemini-key"
    assert "test-gemini-key" not in repr(overridden)
    assert overridden.decision_model == "gemini-decision-2"
    assert overridden.internship_probability_threshold == 0.4
    assert (
        overridden.ai_base_url
        == "https://generativelanguage.googleapis.com/v1beta/openai"
    )
    assert overridden.ai_rpm == 12.0
    assert overridden.decision_rpm == 15.0


def test_company_config_size_tier_validation(tmp_path: Path) -> None:
    for tier in ("1-50", "51-200", "201-1000", "1000+", None):
        cfg = CompanyConfig(
            id="acme",
            name="Acme Corp",
            careers_url="https://acme.example.com/careers",
            fetcher_type="greenhouse",
            size_tier=tier,
        )
        assert cfg.size_tier == tier

    with pytest.raises(ValidationError):
        CompanyConfig(
            id="bad",
            name="Bad Tier",
            careers_url="https://bad.example.com/careers",
            fetcher_type="greenhouse",
            size_tier="500-999",  # type: ignore[arg-type]
        )

    companies_yaml = tmp_path / "companies.yaml"
    companies_yaml.write_text(
        """companies:
  - id: startup
    name: Startup Inc
    careers_url: https://startup.example.com/careers
    fetcher_type: ashby
    size_tier: "1-50"
  - id: bigco
    name: BigCo
    careers_url: https://bigco.example.com/careers
    fetcher_type: greenhouse
    size_tier: "1000+"
""",
        encoding="utf-8",
    )
    loaded = load_companies_config(companies_yaml)
    assert [c.size_tier for c in loaded] == ["1-50", "1000+"]
