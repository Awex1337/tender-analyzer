"""Тесты поиска дублей и книг расчёта в описи."""

from __future__ import annotations

from pathlib import Path

import openpyxl
import pytest

from tender.ingest.dedup import dup_stem, format_rank, mark_answer_books, mark_duplicates, norm_name
from tender.ingest.inventory import DocType, DocumentRecord


def _record(path: str, *, sha256: str = "h", **overrides: object) -> DocumentRecord:
    """Запись описи: расширение берётся из ``path``, остальное задаётся ``overrides``."""
    fields: dict[str, object] = {
        "path": path,
        "ext": Path(path).suffix.lower(),
        "size": 1,
        "sha256": sha256,
    }
    fields.update(overrides)
    return DocumentRecord(**fields)  # type: ignore[arg-type]


def _write_book(path: Path, sheet_name: str) -> Path:
    """Книга ``path`` с одним листом ``sheet_name``."""
    book = openpyxl.Workbook()
    book.active.title = sheet_name
    path.parent.mkdir(parents=True, exist_ok=True)
    book.save(path)
    return path


def test_same_hash_duplicates_keep_first_by_path() -> None:
    records = [
        _record("b/x.pdf", sha256="same"),
        _record("a/x.pdf", sha256="same"),
        _record("c/x.pdf", sha256="same"),
    ]

    mark_duplicates(records)

    by_path = {record.path: record for record in records}
    assert by_path["a/x.pdf"].duplicate_of is None
    assert by_path["a/x.pdf"].duplicate_reason is None
    for path in ("b/x.pdf", "c/x.pdf"):
        assert by_path[path].duplicate_of == "a/x.pdf"
        assert by_path[path].duplicate_reason == "same_hash"
        assert by_path[path].relevant is False


def test_pdf_is_duplicate_of_similarly_named_xlsx() -> None:
    records = [
        _record("Приложение_ВОР изм 2.pdf", sha256="pdf", has_text_layer=True),
        _record("Приложение_ВОР изм 2.xlsx", sha256="xlsx"),
    ]

    mark_duplicates(records)

    by_path = {record.path: record for record in records}
    pdf = by_path["Приложение_ВОР изм 2.pdf"]
    xlsx = by_path["Приложение_ВОР изм 2.xlsx"]
    assert pdf.duplicate_of == "Приложение_ВОР изм 2.xlsx"
    assert pdf.duplicate_reason == "same_doc_other_format"
    assert pdf.relevant is False
    assert xlsx.duplicate_of is None
    assert xlsx.duplicate_reason is None


def test_pdf_without_text_layer_is_duplicate_of_docx() -> None:
    records = [
        _record("Схема.pdf", sha256="pdf", has_text_layer=False),
        _record("Схема.docx", sha256="docx"),
    ]

    mark_duplicates(records)

    by_path = {record.path: record for record in records}
    assert by_path["Схема.pdf"].duplicate_of == "Схема.docx"
    assert by_path["Схема.pdf"].duplicate_reason == "same_doc_other_format"
    assert by_path["Схема.docx"].duplicate_of is None


def test_short_names_are_not_compared() -> None:
    records = [
        _record("1.pdf", sha256="a", has_text_layer=False),
        _record("1.docx", sha256="b"),
    ]

    mark_duplicates(records)

    assert all(record.duplicate_of is None for record in records)


def test_converted_source_is_not_compared_with_target() -> None:
    records = [
        _record("ТЧЗД.doc", sha256="doc", converted_to="ТЧЗД.docx"),
        _record("ТЧЗД.docx", sha256="docx"),
    ]

    mark_duplicates(records)

    assert all(record.duplicate_of is None for record in records)


def test_chain_of_three_points_to_the_best_format() -> None:
    records = [
        _record("a/Схема.pdf", sha256="pdf", has_text_layer=False),
        _record("b/Схема.docx", sha256="docx"),
        _record("c/Схема.rtf", sha256="rtf"),
    ]

    mark_duplicates(records)

    by_path = {record.path: record for record in records}
    assert by_path["b/Схема.docx"].duplicate_of is None
    assert by_path["a/Схема.pdf"].duplicate_of == "b/Схема.docx"
    assert by_path["c/Схема.rtf"].duplicate_of == "b/Схема.docx"


def test_tie_break_prefers_shorter_path() -> None:
    records = [
        _record("a1/Смета.xlsm", sha256="xlsm"),
        _record("b/Смета.xlsx", sha256="xlsx"),
    ]

    mark_duplicates(records)

    by_path = {record.path: record for record in records}
    assert by_path["a1/Смета.xlsm"].duplicate_of == "b/Смета.xlsx"
    assert by_path["a1/Смета.xlsm"].duplicate_reason == "same_doc_other_format"
    assert by_path["b/Смета.xlsx"].duplicate_of is None


def test_unrelated_names_are_not_duplicates() -> None:
    records = [
        _record("Смета.xlsx", sha256="xlsx"),
        _record("Паспорт насоса.pdf", sha256="pdf", has_text_layer=True),
    ]

    mark_duplicates(records)

    assert all(record.duplicate_of is None for record in records)


def test_mark_answer_books_flags_mat_sheet(tmp_path: Path) -> None:
    _write_book(tmp_path / "Расчет.xlsx", "Мат")
    _write_book(tmp_path / "ВОР.xlsx", "Лист1")
    records = [
        _record("Расчет.xlsx", sha256="book"),
        _record("ВОР.xlsx", sha256="vor"),
    ]

    assert mark_answer_books(records, tmp_path) is True

    by_path = {record.path: record for record in records}
    book = by_path["Расчет.xlsx"]
    vor = by_path["ВОР.xlsx"]
    assert book.doc_type == DocType.ANSWER_BOOK
    assert book.doc_type_reason == "книга с листом Мат"
    assert book.relevant is False
    assert "в raw лежит книга расчёта — ей место рядом с raw" in book.warnings
    assert vor.doc_type == DocType.UNKNOWN
    assert vor.duplicate_of is None
    assert vor.duplicate_reason is None


def test_mark_answer_books_reports_unreadable_book(tmp_path: Path) -> None:
    records = [_record("Расчет.xlsx", sha256="book")]

    assert mark_answer_books(records, tmp_path) is False
    assert records[0].doc_type == DocType.UNKNOWN
    assert len(records[0].warnings) == 1
    assert records[0].warnings[0].startswith("не удалось прочитать книгу: ")


def test_norm_name_and_dup_stem() -> None:
    assert norm_name("ТЧКД_И2  ИЗМ") == "тчкд и2 изм"
    assert dup_stem("15ВОР изм 2.pdf") == "вор изм 2"


@pytest.mark.parametrize(
    ("path", "has_text_layer", "expected"),
    [
        ("Смета.xlsx", None, 0),
        ("Смета.xlsm", None, 0),
        ("Схема.docx", None, 1),
        ("Схема.pdf", True, 2),
        ("Схема.pdf", False, 3),
        ("Схема.pdf", None, 3),
        ("Схема.doc", None, 4),
    ],
)
def test_format_rank(path: str, has_text_layer: bool | None, expected: int) -> None:
    record = _record(path, sha256="h", has_text_layer=has_text_layer)
    assert format_rank(record) == expected
