"""Тесты экрана создания нового тендера."""

from __future__ import annotations

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

import tender.ui


def _app() -> AppTest:
    """Запустить приложение Streamlit из файла ``app.py``."""
    return AppTest.from_file(
        Path(tender.ui.__file__).with_name("app.py"), default_timeout=30
    ).run()


def _open_upload(at: AppTest) -> AppTest:
    """Открыть экран «Новый тендер»."""
    return at.radio(key="screen").set_value("Новый тендер").run()


def _tenders_dir(data_dir: Path) -> Path:
    """Каталог с каталогами тендеров."""
    return data_dir / "tenders"


def test_upload_requires_title(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Пустое название не создаёт тендер и показывает ошибку."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))

    at = _open_upload(_app())
    at.file_uploader(key="new-files").set_value(
        [("а.docx", b"1", "application/octet-stream")]
    )
    at.button(key="new-submit").click().run()

    assert not at.exception
    assert "Введите название тендера" in [error.value for error in at.error]
    assert not _tenders_dir(tmp_path).exists()


def test_upload_requires_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Название без файлов не создаёт тендер и показывает ошибку."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))

    at = _open_upload(_app())
    at.text_input(key="new-title").set_value("ПС Южная")
    at.button(key="new-submit").click().run()

    assert not at.exception
    assert "Добавьте файлы тендера" in [error.value for error in at.error]
    assert not _tenders_dir(tmp_path).exists()


def test_upload_creates_and_queues_tender(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Форма создаёт каталог тендера и задачу в очереди."""
    from tender.jobs.queue import list_statuses

    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))

    at = _open_upload(_app())
    at.text_input(key="new-title").set_value("ПС Южная")
    at.file_uploader(key="new-files").set_value(
        [
            ("а.docx", b"1", "application/octet-stream"),
            ("б.pdf", b"2", "application/pdf"),
        ]
    )
    at.button(key="new-submit").click().run()

    assert not at.exception
    raw_dir = _tenders_dir(tmp_path) / "ps-yuzhnaya" / "raw"
    assert sorted(path.name for path in raw_dir.iterdir()) == ["а.docx", "б.pdf"]

    statuses = list_statuses()
    assert len(statuses) == 1
    assert statuses[0].slug == "ps-yuzhnaya"
    assert statuses[0].state == "queued"
    assert at.session_state["slug"] == "ps-yuzhnaya"


def test_upload_rejects_broken_book(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Битая книга результата не создаёт тендер и показывает ошибку."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))

    at = _open_upload(_app())
    at.text_input(key="new-title").set_value("ПС Южная")
    at.file_uploader(key="new-files").set_value(
        [("а.docx", b"1", "application/octet-stream")]
    )
    at.file_uploader(key="new-book").set_value(
        [("book.xlsx", b"not an xlsx", "application/vnd.ms-excel")]
    )
    at.button(key="new-submit").click().run()

    assert not at.exception
    assert at.error
    assert not (_tenders_dir(tmp_path) / "ps-yuzhnaya").exists()
