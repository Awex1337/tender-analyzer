"""Сохранение строки без изменений не должно создавать правку.

Пустые «Марка» и «Единица» в форме равны ``None``, поэтому сохранение строки
с уже пустыми полями не даёт ложного ``after`` и метки «изменено».
"""

from __future__ import annotations

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

import tender.ui
from tender.edits import open_edits
from tender.schema import Category, Position, PositionList, save_positions

_SLUG = "t"
_SCREEN = "Перечень"


def _work(tmp_path: Path) -> Path:
    """Каталог работы тендера с записанным ``result.json``."""
    work = tmp_path / "work" / _SLUG
    work.mkdir(parents=True, exist_ok=True)
    save_positions(
        work / "result.json",
        PositionList(
            tender=_SLUG,
            origin="pipeline",
            positions=[
                Position(name="Кабель", quantity=5, category=Category.MATERIAL),
                Position(
                    name="Шкаф",
                    mark="ШУ-1",
                    unit="шт",
                    quantity=1,
                    category=Category.EQUIPMENT,
                ),
            ],
        ),
    )
    return work


def _open(tmp_path: Path) -> AppTest:
    """Запустить приложение на экране перечня с выбранным тендером."""
    at = AppTest.from_file(
        Path(tender.ui.__file__).with_name("app.py"), default_timeout=30
    ).run()
    assert not at.exception
    at.button(key=f"screen-{_SCREEN}").click().run()
    assert not at.exception
    at.selectbox(key="slug").set_value(_SLUG).run()
    assert not at.exception
    return at


def _select(at: AppTest, no: int) -> None:
    """Выбрать строку ``no`` в таблице перечня."""
    at.session_state["positions-0"] = {
        "selection": {"rows": [no], "columns": [], "cells": []}
    }
    at.run()
    at.button(key="window-open").click().run()
    assert not at.exception


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Каталог данных с тендером и его рабочими файлами."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    (tmp_path / "tenders" / _SLUG / "raw").mkdir(parents=True)
    _work(tmp_path)
    return tmp_path


def test_save_without_changes_creates_no_edit(data_dir: Path) -> None:
    """«Сохранить» без правок оставляет файл правок пустым для обеих строк."""
    work = data_dir / "work" / _SLUG
    for no in (0, 1):
        at = _open(data_dir)
        _select(at, no)
        at.button(key=f"edit-save-0-{no}").click().run()
        assert not at.exception
        assert open_edits(work)[1].rows == []


def test_clearing_mark_stores_none(data_dir: Path) -> None:
    """Очищенная марка сохраняется как ``None``, а не как пустая строка."""
    work = data_dir / "work" / _SLUG
    at = _open(data_dir)
    _select(at, 1)
    at.text_input(key="edit-mark-0-1").set_value("")
    at.button(key="edit-save-0-1").click().run()
    assert not at.exception
    rows = open_edits(work)[1].rows
    assert len(rows) == 1
    assert rows[0].after is not None
    assert rows[0].after.mark is None
