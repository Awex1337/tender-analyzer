"""Тесты показа места в документе."""

from __future__ import annotations

from pathlib import Path

import pytest
from docx import Document
from openpyxl import Workbook
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from tender.preview import TablePreview, docx_table, document_path, pdf_page, xlsx_rows


def make_docx(path: Path) -> Path:
    """DOCX с двумя таблицами и абзацем между ними."""
    document = Document()
    first = document.add_table(rows=2, cols=2)
    first.cell(0, 0).text = "Наименование"
    first.cell(0, 1).text = "Ед."
    first.cell(1, 0).text = "Кабель"
    first.cell(1, 1).text = "м"
    document.add_paragraph("раздел")
    second = document.add_table(rows=3, cols=2)
    second.cell(0, 0).text = "Наименование"
    second.cell(0, 1).text = "Кол-во"
    second.cell(1, 0).text = "Автомат"
    second.cell(1, 1).text = "2"
    second.cell(2, 0).text = "Розетка"
    second.cell(2, 1).text = "4"
    merged = second.cell(2, 0)
    merged.merge(second.cell(2, 1))
    merged.text = "Розетка 4 шт."
    document.save(str(path))
    return path


def make_xlsx(path: Path) -> Path:
    """XLSX с двумя листами и пустой колонкой посередине."""
    book = Workbook()
    first = book.active
    first.title = "Лист1"
    first.append(["Наименование", None, "Кол-во"])
    first.append(["Кабель", None, "100"])
    second = book.create_sheet("Мат")
    second.append(["Наименование", None, "Кол-во"])
    second.append(["Гвоздь", None, "5"])
    book.save(str(path))
    return path


def make_pdf(path: Path) -> Path:
    """PDF из двух страниц."""
    pdf = canvas.Canvas(str(path), pagesize=A4)
    pdf.drawString(72, 720, "Страница 1")
    pdf.showPage()
    pdf.drawString(72, 720, "Страница 2")
    pdf.showPage()
    pdf.save()
    return path


def test_docx_table_finds_second_table_row(tmp_path: Path) -> None:
    """Вторая таблица и нужная строка, объединённые ячейки уже склеены."""
    preview = docx_table(make_docx(tmp_path / "t.docx"), 2, 3)
    assert isinstance(preview, TablePreview)
    assert preview.header == ["Наименование", "Кол-во"]
    assert preview.numbers == [2, 3]
    assert preview.highlight == 3
    assert preview.rows[-1] == ["Розетка 4 шт.", "Розетка 4 шт."]


def test_docx_table_first_row(tmp_path: Path) -> None:
    """Первая строка показывает шапку и строки вокруг неё."""
    preview = docx_table(make_docx(tmp_path / "t.docx"), 1, 1)
    assert preview is not None
    assert preview.numbers == [1, 2]
    assert preview.highlight == 1


def test_docx_table_last_row(tmp_path: Path) -> None:
    """Последняя строка не выходит за конец таблицы."""
    preview = docx_table(make_docx(tmp_path / "t.docx"), 2, 3, around=1)
    assert preview is not None
    assert preview.numbers == [2, 3]
    assert preview.rows[-1] == ["Розетка 4 шт.", "Розетка 4 шт."]


def test_docx_table_row_out_of_range(tmp_path: Path) -> None:
    """Строки за пределами таблицы нет."""
    assert docx_table(make_docx(tmp_path / "t.docx"), 2, 9) is None


def test_docx_table_out_of_range(tmp_path: Path) -> None:
    """Таблицы с таким номером нет."""
    assert docx_table(make_docx(tmp_path / "t.docx"), 3, 1) is None


def test_xlsx_rows_drops_empty_column(tmp_path: Path) -> None:
    """Пустая колонка отброшена, шапка — буквы оставшихся колонок."""
    preview = xlsx_rows(make_xlsx(tmp_path / "t.xlsx"), "Мат", 2)
    assert preview is not None
    assert preview.header == ["A", "C"]
    assert preview.rows == [["Наименование", "Кол-во"], ["Гвоздь", "5"]]
    assert preview.numbers == [1, 2]
    assert preview.highlight == 2


def test_xlsx_rows_missing_sheet(tmp_path: Path) -> None:
    """Листа с таким именем нет."""
    assert xlsx_rows(make_xlsx(tmp_path / "t.xlsx"), "Нет", 1) is None


def test_xlsx_rows_row_out_of_range(tmp_path: Path) -> None:
    """Лист короче запрошенной строки."""
    assert xlsx_rows(make_xlsx(tmp_path / "t.xlsx"), "Мат", 99) is None


def test_pdf_page_png(tmp_path: Path) -> None:
    """Страницы pdf отдаются как PNG и различаются."""
    path = make_pdf(tmp_path / "t.pdf")
    first = pdf_page(path, 1)
    second = pdf_page(path, 2)
    assert first.startswith(b"\x89PNG")
    assert second.startswith(b"\x89PNG")
    assert first != second


def test_document_path(tmp_path: Path) -> None:
    """Файл внутри files отдаётся, остальные пути — нет."""
    files = tmp_path / "files"
    files.mkdir()
    (files / "a.docx").write_bytes(b"x")
    (tmp_path / "secret.txt").write_text("секрет", encoding="utf-8")
    assert document_path(tmp_path, "a.docx") == (files / "a.docx").resolve()
    assert document_path(tmp_path, "нет.docx") is None
    assert document_path(tmp_path, "../secret.txt") is None
