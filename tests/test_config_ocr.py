"""Настройки OCR в :mod:`tender.config`."""

from __future__ import annotations

from pathlib import Path

import pytest

from tender.config import ocr_cache_dir, ocr_settings

_ENV = (
    "TENDER_OCR",
    "TENDER_OCR_LANG",
    "TENDER_OCR_DPI",
    "TENDER_OCR_PSM",
    "TENDER_OCR_MIN_CONF",
    "TENDER_OCR_TIMEOUT",
    "TENDER_OCR_BASE",
    "TENDER_OCR_MODEL",
    "TENDER_OCR_MAX_PX",
    "TENDER_LLM_BASE",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Убрать настройки OCR и LLM из окружения хоста."""
    for name in _ENV:
        monkeypatch.delenv(name, raising=False)


def test_defaults() -> None:
    settings = ocr_settings()

    assert settings.engine == "tesseract"
    assert settings.lang == "rus+eng"
    assert settings.dpi == 300
    assert settings.psm == 6
    assert settings.min_conf == 20
    assert settings.timeout == 600
    assert settings.base == "http://localhost:1234/v1"
    assert settings.model == ""
    assert settings.max_px == 2048


def test_every_variable_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {
        "TENDER_OCR": "VLM",
        "TENDER_OCR_LANG": "rus",
        "TENDER_OCR_DPI": "400",
        "TENDER_OCR_PSM": "6",
        "TENDER_OCR_MIN_CONF": "35",
        "TENDER_OCR_TIMEOUT": "90",
        "TENDER_OCR_BASE": "http://gpu:5000/v1",
        "TENDER_OCR_MODEL": "ocr-model",
        "TENDER_OCR_MAX_PX": "1600",
    }.items():
        monkeypatch.setenv(name, value)

    settings = ocr_settings()

    assert settings.engine == "vlm"
    assert settings.lang == "rus"
    assert settings.dpi == 400
    assert settings.psm == 6
    assert settings.min_conf == 35
    assert settings.timeout == 90
    assert settings.base == "http://gpu:5000/v1"
    assert settings.model == "ocr-model"
    assert settings.max_px == 1600


def test_base_is_independent_of_llm_base(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TENDER_LLM_BASE", "http://llm:1234/v1")

    assert ocr_settings().base == "http://localhost:1234/v1"
    monkeypatch.setenv("TENDER_OCR_BASE", "http://llm:1234/v1")
    assert ocr_settings().base == "http://llm:1234/v1"


@pytest.mark.parametrize("value", ["none", "None", " none "])
def test_none_engine(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("TENDER_OCR", value)

    assert ocr_settings().engine == "none"


def test_unknown_engine_is_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TENDER_OCR", "paddle")

    with pytest.raises(ValueError, match="допустимые значения"):
        ocr_settings()


def test_cache_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))

    assert ocr_cache_dir() == tmp_path / "cache" / "ocr"
