"""Tests for the data-path and LLM settings helpers of :mod:`tender.config`."""

from __future__ import annotations

from pathlib import Path

import pytest

from tender.config import (
    LLM_BASE_ENV_VAR,
    LLM_MAX_CHARS_ENV_VAR,
    LLM_MODEL_ENV_VAR,
    LLM_TIMEOUT_ENV_VAR,
    llm_cache_dir,
    llm_settings,
    work_dir,
)

# All LLM variables are deleted before every test so the defaults are predictable.
_LLM_ENV_VARS = (
    "TENDER_LLM_PROVIDER",
    LLM_BASE_ENV_VAR,
    LLM_MODEL_ENV_VAR,
    LLM_MAX_CHARS_ENV_VAR,
    LLM_TIMEOUT_ENV_VAR,
)


@pytest.fixture(autouse=True)
def _clean_llm_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Убрать настройки LLM из окружения, чтобы тесты не зависели от хоста."""
    for name in _LLM_ENV_VARS:
        monkeypatch.delenv(name, raising=False)


def test_work_dir_and_llm_cache_dir_are_not_created(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Пути считаются от TENDER_DATA_DIR и не создаются на диске."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))

    assert work_dir("abc") == tmp_path / "work" / "abc"
    assert llm_cache_dir() == tmp_path / "cache" / "llm"

    assert not (tmp_path / "work").exists()
    assert not (tmp_path / "cache").exists()


def test_llm_settings_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    """Без переменных окружения используются значения по умолчанию."""
    settings = llm_settings()
    assert settings.provider == "strata"
    assert settings.model == "qwen4-35b-a3b-ud-iq4_xs"
    assert settings.timeout == 180.0
    assert settings.max_chars == 40000
    assert settings.base_url == "http://localhost:8080/v1"


def test_lmstudio_rollback(monkeypatch):
    monkeypatch.setenv("TENDER_LLM_PROVIDER", "lmstudio")
    settings = llm_settings()
    assert settings.provider == "lmstudio"
    assert settings.base_url == "http://localhost:1234/v1"
    assert settings.model == "auto"
    assert settings.max_chars == 40000
    assert settings.timeout == 300.0


def test_llm_settings_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Значения берутся из окружения и приводятся к нужным типам."""
    monkeypatch.setenv(LLM_BASE_ENV_VAR, "http://localhost:8080/v1")
    monkeypatch.setenv(LLM_MODEL_ENV_VAR, "qwen")
    monkeypatch.setenv(LLM_MAX_CHARS_ENV_VAR, "1000")
    monkeypatch.setenv(LLM_TIMEOUT_ENV_VAR, "12.5")

    settings = llm_settings()

    assert settings.base_url == "http://localhost:8080/v1"
    assert settings.model == "qwen"
    assert settings.max_chars == 1000
    assert settings.timeout == 12.5
    assert isinstance(settings.max_chars, int)
    assert isinstance(settings.timeout, float)
