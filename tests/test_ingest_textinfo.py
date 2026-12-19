"""Тесты извлечения головы текста и распознавания книги расчёта."""

from __future__ import annotations

from pathlib import Path

import openpyxl
from docx import Document

from ingest_helpers import make_pdf
from tender.ingest.textinfo import extract_head, is_answer_book, xlsx_sheet_names

# Текст первого абзаца .docx-документа.
_PARAGRAPH = "Расчет стоимости оборудования и материалов по тендеру"

# Значение ячейки первой строки книги.
_FIRST_ROW_VALUE = "Кабель ВВГнг 3х2,5"

# Значение ячейки строки 50, за пределами читаемых 40 строк.
_FAR_ROW_VALUE = "Данные строки 50"

# Текст первой страницы PDF.
_PDF_TEXT = "Tender specification head"


def _write_book(path: Path, sheet_names: list[str], rows: dict[str, list[tuple]]) -> Path:
    """Создать книгу ``path`` с листами ``sheet_names`` и их строками."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    book = openpyxl.Workbook()
    book.active.title = sheet_names[0]
    for name in sheet_names[1:]:
        book.create_sheet(name)
    for name, sheet_rows in rows.items():
        for row in sheet_rows:
            book[name].append(row)
    book.save(target)
    return target


def test_xlsx_sheet_names(tmp_path: Path) -> None:
    book_path = _write_book(
        tmp_path / "book.xlsx",
        ["Мат", "Расчет"],
        {"Мат": [(1, "Кабель", "м", 100)]},
    )
    assert xlsx_sheet_names(book_path) == ["Мат", "Расчет"]


def test_is_answer_book_true_for_mat_sheet(tmp_path: Path) -> None:
    book_path = _write_book(
        tmp_path / "book.xlsx",
        ["Мат", "Расчет"],
        {"Мат": [(1, "Кабель", "м", 100)]},
    )
    assert is_answer_book(book_path) is True


def test_is_answer_book_false_without_mat_sheet(tmp_path: Path) -> None:
    book_path = _write_book(
        tmp_path / "book.xlsx",
        ["Расчет", "Лист1"],
        {"Расчет": [(1, "Кабель", "м", 100)]},
    )
    assert is_answer_book(book_path) is False


def test_is_answer_book_false_for_docx(tmp_path: Path) -> None:
    doc_path = tmp_path / "spec.docx"
    document = Document()
    document.add_paragraph(_PARAGRAPH)
    document.save(doc_path)
    assert is_answer_book(doc_path) is False


def test_extract_head_docx(tmp_path: Path) -> None:
    doc_path = tmp_path / "spec.docx"
    document = Document()
    document.add_paragraph(_PARAGRAPH)
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Кабель ВВГнг 3х2,5"
    table.cell(0, 1).text = "100 м"
    document.save(doc_path)

    head = extract_head(doc_path)

    assert head.startswith(_PARAGRAPH)
    assert "Кабель ВВГнг 3х2,5" in head
    assert "100 м" in head


def test_extract_head_xlsx_reads_only_first_rows(tmp_path: Path) -> None:
    rows = [(1, _FIRST_ROW_VALUE, "м", 100)]
    rows += [(index, None, None, None) for index in range(2, 50)]
    rows.append((50, _FAR_ROW_VALUE, "м", 1))
    book_path = _write_book(tmp_path / "book.xlsx", ["Мат"], {"Мат": rows})

    head = extract_head(book_path)

    assert _FIRST_ROW_VALUE in head
    assert _FAR_ROW_VALUE not in head


def test_extract_head_pdf(tmp_path: Path) -> None:
    pdf_path = make_pdf(tmp_path / "spec.pdf", [_PDF_TEXT])

    head = extract_head(pdf_path)

    assert _PDF_TEXT in head


def test_extract_head_txt_returns_empty(tmp_path: Path) -> None:
    txt_path = tmp_path / "notes.txt"
    txt_path.write_text("простой текст", encoding="utf-8")

    assert extract_head(txt_path) == ""
