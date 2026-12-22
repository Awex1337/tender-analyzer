"""Экран «Перечень»: таблица, фильтры и выбор строки на синтетических данных."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

import tender.ui
from tender.schema import Category, Position, PositionList, save_positions

_SLUG = "test"

# Ожидаемый порядок столбцов таблицы перечня.
COLUMNS: tuple[str, ...] = (
    "№",
    "Наименование",
    "Ед.",
    "Кол-во",
    "Что проверить",
    "Категория",
    "Группа",
    "Примечание",
    "Источник",
    "Правка",
)

# Сообщение, когда перечень ещё не собран.
NO_RESULT = "Перечня ещё нет: сначала обработайте тендер."


def _positions() -> list[Position]:
    """Четыре позиции: две требуют проверки, две нет."""
    return [
        Position(
            name="Балка",
            mark="Б1",
            quantity=1.5,
            unit="т",
            category=Category.MATERIAL,
            group="Металл",
            qty_conflict=True,
        ),
        Position(
            name="Кабель",
            quantity=120.0,
            unit="м",
            category=Category.MATERIAL,
            group="Электрика",
            flags=["ocr"],
        ),
        Position(
            name="Насос",
            quantity=2.0,
            unit="шт",
            category=Category.EQUIPMENT,
            group="Оборудование",
            customer_supplied=True,
            note="поставка Заказчика",
        ),
        Position(
            name="Лист стальной",
            quantity=3.0,
            unit="т",
            category=Category.MATERIAL,
            group="Металл",
        ),
    ]


def _make_tender(data_dir: Path) -> Path:
    """Каталог тендера с ``raw`` и рабочим каталогом с ``result.json``."""
    raw = data_dir / "tenders" / _SLUG / "raw"
    raw.mkdir(parents=True)
    (raw / "spec.pdf").write_bytes(b"%PDF-1.4\n")
    work = data_dir / "work" / _SLUG
    work.mkdir(parents=True)
    save_positions(
        work / "result.json",
        PositionList(tender=_SLUG, origin="pipeline", positions=_positions()),
    )
    return work


def _open_screen(at: AppTest) -> AppTest:
    """Запустить приложение, открыть экран «Перечень» и выбрать тендер."""
    at.radio(key="screen").set_value("Перечень").run()
    assert not at.exception
    at.selectbox(key="slug").set_value(_SLUG).run()
    assert not at.exception
    return at


@pytest.fixture
def app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[AppTest, Path]:
    """Приложение с одним тендером и его рабочий каталог."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    work = _make_tender(tmp_path)
    at = AppTest.from_file(
        Path(tender.ui.__file__).with_name("app.py"), default_timeout=30
    ).run()
    assert not at.exception
    return _open_screen(at), work


def test_shows_count_and_table(app: tuple[AppTest, Path]) -> None:
    """Заголовок с числом позиций и таблица из четырёх строк."""
    at, _ = app
    assert any("Позиций 4, проверить 2" in element.value for element in at.markdown)

    frame = at.dataframe[0].value
    assert isinstance(frame, pd.DataFrame)
    assert len(frame) == 4
    assert tuple(frame.columns) == COLUMNS
    assert frame["Наименование"].tolist() == [
        "Балка Б1",
        "Кабель",
        "Насос",
        "Лист стальной",
    ]
    assert frame["Ед."].tolist() == ["т", "м", "шт", "т"]
    assert frame["Кол-во"].tolist() == ["1,5", "120", "2", "3"]
    assert frame["Категория"].tolist() == ["Материал", "Материал", "Оборудование", "Материал"]
    assert frame["Группа"].tolist() == ["Металл", "Электрика", "Оборудование", "Металл"]
    assert frame["Примечание"].tolist() == ["", "", "поставка Заказчика", ""]


def test_check_filter_leaves_two_rows(app: tuple[AppTest, Path]) -> None:
    """Отбор «только требующие проверки» оставляет две строки и сбрасывает выбор."""
    at, _ = app
    before = at.session_state.get("table-no", 0)

    at.toggle(key="filter-check").set_value(True).run()
    assert not at.exception
    assert len(at.dataframe[0].value) == 2
    assert at.session_state["table-no"] == before + 1


def test_text_search_narrows_table(app: tuple[AppTest, Path]) -> None:
    """Поиск по наименованию оставляет только подходящие строки."""
    at, _ = app
    at.text_input(key="filter-text").set_value("кабел").run()
    assert not at.exception

    frame = at.dataframe[0].value
    assert frame["Наименование"].tolist() == ["Кабель"]


def test_selection_shows_source_panel(app: tuple[AppTest, Path]) -> None:
    """Выбор строки показывает форму правки и панель источника."""
    at, _ = app
    at.session_state["positions-0"] = {
        "selection": {"rows": [1], "columns": [], "cells": []}
    }
    at.run()
    assert not at.exception
    assert [element.value for element in at.subheader] == [
        "Правка строки",
        "Откуда взято",
    ]
    assert any("Источника нет" in element.value for element in at.info)


def test_without_result_shows_info(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Без ``result.json`` экран сообщает, что перечня ещё нет."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    raw = tmp_path / "tenders" / _SLUG / "raw"
    raw.mkdir(parents=True)
    (raw / "spec.pdf").write_bytes(b"%PDF-1.4\n")

    at = AppTest.from_file(
        Path(tender.ui.__file__).with_name("app.py"), default_timeout=30
    ).run()
    assert not at.exception
    at = _open_screen(at)
    assert any(NO_RESULT in element.value for element in at.info)


def test_check_rows_match_export_sheet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Число спорных позиций равно числу строк листа «Проверка» в выгрузке."""
    from tender.export.result_xlsx import export_result_xlsx

    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    positions = _positions()
    path = tmp_path / "book.xlsx"
    export_result_xlsx(positions, [], [], [], [], [], path)

    sheet = pd.read_excel(path, sheet_name="Проверка")
    assert len(sheet) == sum(
        1 for position in positions if position.qty_conflict or position.flags
    )
