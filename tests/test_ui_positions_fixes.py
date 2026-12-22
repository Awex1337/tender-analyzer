"""Проверки экрана «Перечень»: подпись книги и действия при пустом отборе."""

from __future__ import annotations

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

import tender.ui
from tender.schema import Position, PositionList, save_positions

SLUG = "t"

PREPARE_HINT = "Книга собрана: можно скачать."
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


def _buttons(at: AppTest, key: str) -> list:
    """Кнопки приложения с ключом ``key``; пустой список, если их нет."""
    return [button for button in at.button if button.key == key]


def _prepare(at: AppTest) -> None:
    """Нажать «Подготовить xlsx» без дополнительного прогона приложения.

    ``_prepare`` вызывает ``bump()``, поэтому обычный ``click().run()``
    пересоздаёт ключи виджетов и не даёт проверить кнопку в том же рендере.
    """
    button = at.button(key="prepare-xlsx")
    button._set_on_click()
    assert not at.exception


def _screen(data_dir: Path) -> AppTest:
    """Приложение на экране «Перечень» с выбранным тендером ``SLUG``."""
    at = AppTest.from_file(
        Path(tender.ui.__file__).with_name("app.py"), default_timeout=30
    ).run()
    assert not at.exception
    at.radio(key="screen").set_value("Перечень").run()
    assert not at.exception
    at.selectbox(key="slug").set_value(SLUG).run()
    assert not at.exception
    return at


def test_hint_follows_download_button(data_dir: Path) -> None:
    """Подпись книги видна только вместе с кнопкой скачивания."""
    at = _screen(data_dir)

    _prepare(at)
    assert not at.exception
    assert not at.error
    assert len(_buttons(at, "download-xlsx")) == 1
    assert PREPARE_HINT in at.caption.values

    at.text_input(key="add-name-0").set_value("Новая")
    at.button(key="add-save-0").click().run()
    assert not at.exception
    assert not at.error
    assert _buttons(at, "download-xlsx") == []
    assert PREPARE_HINT not in at.caption.values


def test_add_and_prepare_without_visible_rows(data_dir: Path) -> None:
    """Добавление строки и подготовка книги работают при пустом отборе."""
    at = _screen(data_dir)

    at.text_input(key="filter-text").set_value("ййййй").run()
    assert not at.exception
    assert NO_ROWS_TEXT in at.info.values
    assert len(_buttons(at, "prepare-xlsx")) == 1
    assert [button for button in at.button if button.key.startswith("add-save-")]
