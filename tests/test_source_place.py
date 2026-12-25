"""Тесты человекочитаемого места источника и его выгрузки в ``result.xlsx``."""

from __future__ import annotations

from pathlib import Path

import openpyxl
import pytest

from tender.export.result_xlsx import SHEET_NODES, SHEET_REJECTED, export_result_xlsx
from tender.review import source_files, source_place
from tender.schema import NodeDetail, Position, RejectedPosition, SourceRef


def test_source_place_describes_table_row() -> None:
    """Таблица Word: файл, таблица и строка."""
    source = SourceRef(file="ТЗ.docx", table=6, row=4)
    assert source_place(source) == "ТЗ.docx, таблица 6, строка 4"


@pytest.mark.parametrize(
    ("files", "text"),
    [
        ([], ""),
        (["Том 1/ВОР.xlsx"], "ВОР.xlsx"),
        (["ВОР.xlsx", "ВОР.xlsx"], "ВОР.xlsx"),
        (["ВОР.xlsx", "ТЗ.docx", "Том 2/ТЗ.docx"], "ВОР.xlsx и ещё 2"),
    ],
)
def test_source_files(files: list[str], text: str) -> None:
    """Имя файла без папок; повторы одного файла не считаются."""
    position = Position(name="Щит", sources=[SourceRef(file=file) for file in files])
    assert source_files(position) == text


def test_source_place_describes_paragraph() -> None:
    """Обычный текст Word: номер строки называется абзацем."""
    source = SourceRef(file="ТЗ.docx", row=12)
    assert source_place(source) == "ТЗ.docx, абзац 12"


def test_source_place_describes_sheet_row() -> None:
    """Лист книги: лист и строка."""
    source = SourceRef(file="ВОР.xlsx", sheet="КСР", row=40)
    assert source_place(source) == "ВОР.xlsx, лист «КСР», строка 40"


def test_source_place_describes_page() -> None:
    """Страница PDF."""
    source = SourceRef(file="ОЛ.pdf", page=2)
    assert source_place(source) == "ОЛ.pdf, стр. 2"


def test_source_place_of_none_is_empty() -> None:
    """Без источника место неизвестно."""
    assert source_place(None) == ""


@pytest.mark.parametrize(
    ("sheet_name", "cell"),
    [(SHEET_REJECTED, "E2"), (SHEET_NODES, "F2")],
)
def test_export_writes_full_source_place(tmp_path: Path, sheet_name: str, cell: str) -> None:
    """Листы «Отброшено» и «Состав узлов» показывают полное место источника."""
    position = Position(
        name="Кабель ВВГнг(А)-LS 3х2,5",
        unit="м",
        quantity=120.0,
        sources=[SourceRef(file="ТЗ.docx", table=6, row=4)],
    )
    rejected = [RejectedPosition(position=position, reason="работа")]
    details = [NodeDetail(node="Рама Р-1", count=8, position=position)]
    path = export_result_xlsx(
        positions=[],
        rejected=rejected,
        details=details,
        path=tmp_path / "result.xlsx",
    )

    book = openpyxl.load_workbook(path)
    try:
        assert book[sheet_name][cell].value == "ТЗ.docx, таблица 6, строка 4"
    finally:
        book.close()
