"""Проверка экрана «Перечень»: действия при пустом отборе."""

from __future__ import annotations

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

import tender.ui
from tender.schema import Position, PositionList, save_positions

SLUG = "t"

NO_ROWS_TEXT = "Нет строк по этим условиям."


def _positions() -> list[Position]:
    """Две синтетические позиции перечня."""
    return [
        Position(name="Шкаф", unit="шт", quantity=2.0, group="Щитовое"),
        Position(name="Кабель", unit="м", quantity=100.0, group="Провода"),
    ]


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Каталог данных с тендером ``SLUG`` и его перечнем."""
    root = tmp_path / "data"
    monkeypatch.setenv("TENDER_DATA_DIR", str(root))
    (root / "tenders" / SLUG / "raw").mkdir(parents=True)
    work = root / "work" / SLUG
    work.mkdir(parents=True)
    save_positions(
        work / "result.json",
        PositionList(tender=SLUG, origin="pipeline", positions=_positions()),
    )
    return root


def _screen(data_dir: Path) -> AppTest:
    """Приложение на экране «Перечень» с выбранным тендером ``SLUG``."""
    at = AppTest.from_file(
        Path(tender.ui.__file__).with_name("app.py"), default_timeout=30
    ).run()
    assert not at.exception
    at.button(key="screen-Перечень").click().run()
    assert not at.exception
    at.selectbox(key="slug").set_value(SLUG).run()
    assert not at.exception
    return at


def test_add_and_download_without_visible_rows(data_dir: Path) -> None:
    """Добавить строку и скачать книгу можно и при пустом отборе."""
    at = _screen(data_dir)

    at.text_input(key="filter-text").set_value("ййййй").run()
    assert not at.exception
    assert NO_ROWS_TEXT in at.info.values
    assert [button.key for button in at.download_button] == ["download-xlsx"]
    assert not at.button(key="insert-end").disabled
