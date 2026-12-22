"""Проверки запуска Streamlit-приложения анализа тендеров."""

from __future__ import annotations

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

import tender.ui


def _app() -> AppTest:
    """Приложение из ``app.py`` пакета ``tender.ui``."""
    return AppTest.from_file(
        Path(tender.ui.__file__).with_name("app.py"), default_timeout=30
    )


def _make_tender(data_dir: Path, slug: str) -> None:
    """Каталог тендера, которого видит приложение: ``raw`` обязателен."""
    (data_dir / "tenders" / slug / "raw").mkdir(parents=True)


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Каталог данных в ``tmp_path`` и указание приложения на него."""
    folder = tmp_path / "data"
    folder.mkdir()
    monkeypatch.setenv("TENDER_DATA_DIR", str(folder))
    return folder


def test_app_opens_without_tenders(data_dir: Path) -> None:
    """Пустой каталог данных: приложение открывается без исключений."""
    at = _app().run()

    assert not at.exception


def test_app_opens_with_tenders(data_dir: Path) -> None:
    """Оба тендера доступны в выпадающем списке выбора тендера."""
    _make_tender(data_dir, "a")
    _make_tender(data_dir, "b")

    at = _app().run()

    assert not at.exception
    assert set(at.selectbox(key="slug").options) == {"a", "b"}


def test_error_shown_once(data_dir: Path) -> None:
    """Сохранённая ошибка показывается один раз и исчезает."""
    at = _app().run()
    assert not at.exception

    at.session_state["error"] = "битая книга"
    at = at.run()

    assert not at.exception
    assert [error.value for error in at.error] == ["битая книга"]

    at = at.run()

    assert not at.exception
    assert at.error == []
