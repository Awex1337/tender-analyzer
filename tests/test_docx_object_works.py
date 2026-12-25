"""Таблица Word «Объект | Перечень работ | …»: у каждой работы своё название (придуманные строки)."""

from __future__ import annotations

from pathlib import Path

from docx import Document
from record_helpers import record

from tender.extract.base import ExtractResult
from tender.extract.docx_tables import extract
from tender.extract.left_rows import WITH_WORK

_HEADER = ("№", "Наименование объекта", "Перечень работ", "Ед. изм.", "Кол-во")
_SUPPLY = ("Материалы", "Ед. изм.", "Кол-во")


def _read(tmp_path: Path, rows: list[tuple[str, ...]], merge: tuple[int, int, int] | None = None) -> ExtractResult:
    document = Document()
    table = document.add_table(rows=len(rows), cols=len(rows[0]))
    for row, values in zip(table.rows, rows, strict=True):
        for cell, text in zip(row.cells, values, strict=True):
            cell.text = text
    if merge is not None:
        column, first, last = merge
        table.cell(first, column).merge(table.cell(last, column))
    path = tmp_path / "а.docx"
    document.save(path)
    return extract(record(path.name), path, None)


def test_each_work_has_own_name_and_amount(tmp_path: Path) -> None:
    """Название объекта общее на все строки, а названием работы служит её графа."""
    rows = [
        _HEADER,
        ("1", "Ремонт склада", "Окраска стен", "м2", "40"),
        ("2", "", "Настил пола", "м2", "25"),
        ("3", "", "Уборка", "", ""),
    ]
    result = _read(tmp_path, rows, merge=(1, 1, 3))
    assert [(work.name, work.unit, work.quantity) for work in result.works] == [
        ("Окраска стен", "м2", 40),
        ("Настил пола", "м2", 25),
        ("Уборка", None, None),
    ]
    assert all(work.note is None for work in result.works)
    assert not result.positions


def test_different_objects_are_named(tmp_path: Path) -> None:
    rows = [_HEADER, ("1", "Склад", "Окраска стен", "м2", "40"), ("2", "Гараж", "Окраска стен", "м2", "25")]
    assert [work.note for work in _read(tmp_path, rows).works] == ["объект: Склад", "объект: Гараж"]


def test_materials_beside_works_are_shown(tmp_path: Path) -> None:
    """Материалы рядом с работами видны с причиной; объединённая ячейка работы читается один раз."""
    rows = [
        (*_HEADER, *_SUPPLY),
        ("1", "Ремонт склада", "Окраска стен", "м2", "40", "Краска", "кг", "8"),
        ("", "Ремонт склада", "", "", "", "Валик", "шт", "2"),
    ]
    result = _read(tmp_path, rows, merge=(2, 1, 2))
    assert [work.name for work in result.works] == ["Окраска стен"]
    left = [row for row in result.leftovers.rows if row.reason == WITH_WORK]
    assert [row.text.split(" | ")[0] for row in left] == ["Краска", "Валик"]


def test_product_table_is_read_as_before(tmp_path: Path) -> None:
    """Обычная таблица изделий под это правило не попадает."""
    rows = [("№", "Наименование", "Ед. изм.", "Кол-во"), ("1", "Полка", "шт", "2")]
    result = _read(tmp_path, rows)
    assert [row.name for row in result.positions] == ["Полка"] and not result.works
