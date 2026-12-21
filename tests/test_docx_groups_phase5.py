"""Строки-группы с нумерацией в таблицах Word: категория и состав позиций."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from docx import Document

from tender.extract.docx_tables import extract
from tender.ingest.inventory import DocumentRecord


def _make_doc(rel_path: str) -> DocumentRecord:
    return DocumentRecord(path=rel_path, ext=".docx", size=0, sha256="0" * 64)


def _make_table_docx(path: Path) -> None:
    document = Document()
    table = document.add_table(rows=4, cols=4)
    rows = [
        ["№", "Наименование", "Ед. изм.", "Кол-во"],
        ["1", "Оборудование", "Оборудование", "Оборудование"],
        ["2.", "Материалы", "", ""],
        ["2.2", "Лента", "", ""],
    ]
    for row, values in zip(table.rows, rows):
        for cell, value in zip(row.cells, values):
            cell.text = value
    document.save(path)


@pytest.fixture()
def result(tmp_path: Path) -> Any:
    path = tmp_path / "spec.docx"
    _make_table_docx(path)
    return extract(_make_doc("spec.docx"), path)


def test_group_rows_are_not_positions(result: Any) -> None:
    names = [position.name for position in result.positions]
    assert names == ["Лента"]
    assert "Оборудование" not in names
    assert "Материалы" not in names


def test_numbered_group_sets_category(result: Any) -> None:
    assert [position.category.value for position in result.positions] == ["material"]


def test_numbered_group_keeps_group(result: Any) -> None:
    assert [position.group for position in result.positions] == ["Материалы"]


def test_position_without_quantity_is_kept(result: Any) -> None:
    assert [position.name for position in result.positions] == ["Лента"]
    assert result.positions[0].quantity is None
    assert result.positions[0].unit is None
