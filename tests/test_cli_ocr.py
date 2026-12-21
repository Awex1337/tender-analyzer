"""Ключи OCR команды ``tender extract``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from test_cli_extract import SLUG, _make_work

from tender import cli
from tender.extract.run import ExtractSummary
from tender.pdf.ocr import OcrUnavailable


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("TENDER_OCR", raising=False)
    return _make_work(tmp_path)


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Подменить run_extract и make_ocr, запоминая переданное."""
    seen: dict[str, Any] = {}

    def fake_run(slug: str, llm: Any = None, only: Any = None, ocr: Any = None) -> ExtractSummary:
        seen["ocr"] = ocr
        return ExtractSummary(ocr_pages=3, dismantled=2, dropped=1)

    def fake_make(settings: Any) -> Any:
        seen["engine"] = settings.engine
        return f"движок-{settings.engine}"

    monkeypatch.setattr(cli, "run_extract", fake_run)
    monkeypatch.setattr(cli, "make_ocr", fake_make)
    return seen


@pytest.mark.parametrize("flags", [["--ocr", "none"], ["--no-ocr"], ["--ocr", "vlm", "--no-ocr"]])
def test_ocr_disabled(work: Path, calls: dict[str, Any], capsys: pytest.CaptureFixture[str],
                      flags: list[str]) -> None:
    code = cli.main(["extract", "--tender", SLUG, "--no-llm", *flags])

    assert code == 0
    assert "OCR отключён" in capsys.readouterr().out
    assert calls["ocr"] is None
    assert "engine" not in calls


def test_default_engine_from_env(work: Path, calls: dict[str, Any], capsys: pytest.CaptureFixture[str],
                                 monkeypatch: pytest.MonkeyPatch) -> None:
    cli.main(["extract", "--tender", SLUG, "--no-llm"])
    assert "OCR: tesseract" in capsys.readouterr().out
    assert calls["ocr"] == "движок-tesseract"

    monkeypatch.setenv("TENDER_OCR", "vlm")
    cli.main(["extract", "--tender", SLUG, "--no-llm"])
    assert calls["engine"] == "vlm"


def test_ocr_flag_overrides_env(work: Path, calls: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TENDER_OCR", "none")

    cli.main(["extract", "--tender", SLUG, "--no-llm", "--ocr", "tesseract"])

    assert calls["engine"] == "tesseract"


def test_ocr_unavailable_continues(work: Path, calls: dict[str, Any], capsys: pytest.CaptureFixture[str],
                                   monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(settings: Any) -> Any:
        raise OcrUnavailable("tesseract не найден: sudo apt install tesseract-ocr tesseract-ocr-rus")

    monkeypatch.setattr(cli, "make_ocr", broken)

    code = cli.main(["extract", "--tender", SLUG, "--no-llm"])

    out = capsys.readouterr().out
    assert code == 0
    assert (
        "OCR недоступен (tesseract не найден: sudo apt install tesseract-ocr tesseract-ocr-rus), "
        "сканы будут пропущены"
    ) in out
    assert calls["ocr"] is None


def test_summary_lines(work: Path, calls: dict[str, Any], capsys: pytest.CaptureFixture[str]) -> None:
    cli.main(["extract", "--tender", SLUG, "--no-llm", "--no-ocr"])

    out = capsys.readouterr().out
    assert "OCR-страниц: 3" in out
    assert "Демонтаж: 2" in out
    assert "Отброшено проверкой: 1" in out
    assert f"Отчёт: {work / 'extract_report.md'}" in out


def test_invalid_env_engine(work: Path, calls: dict[str, Any], capsys: pytest.CaptureFixture[str],
                            monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TENDER_OCR", "paddle")

    code = cli.main(["extract", "--tender", SLUG, "--no-llm"])

    assert code == 1
    assert "TENDER_OCR" in capsys.readouterr().err
