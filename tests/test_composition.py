"""Проверка состава пакета: что прочитается, что нет и чего не хватает."""

from __future__ import annotations

from datetime import datetime
from pathlib import PurePosixPath

import pytest

from tender.composition import UNKNOWN_NOTE, FileCheck, check_composition, scan_text
from tender.ingest.inventory import DocType, DocumentRecord, Inventory


def record(path: str, doc_type: DocType = DocType.UNKNOWN, **fields: object) -> DocumentRecord:
    """Запись описи с обязательными полями."""
    return DocumentRecord(
        path=path,
        ext=PurePosixPath(path).suffix,
        size=1,
        sha256=path,
        doc_type=doc_type,
        **fields,  # type: ignore[arg-type]
    )


def check(*records: DocumentRecord) -> dict[str, FileCheck]:
    """Файлы состава по пути."""
    inv = Inventory(tender="t", created_at=datetime.now(), documents=list(records))
    return {item.path: item for item in check_composition(inv).files}


def has_tech_part(*records: DocumentRecord) -> bool:
    """Нашлась ли техническая часть."""
    inv = Inventory(tender="t", created_at=datetime.now(), documents=list(records))
    return check_composition(inv).has_tech_part


def test_tech_part_found_and_missing() -> None:
    """Техническая часть засчитывается, только если её можно прочитать."""
    assert has_tech_part(record("а.docx", DocType.TECH_PART, relevant=True))
    assert not has_tech_part(record("а.xlsx", DocType.VOR, relevant=True))
    assert not has_tech_part(record("а.doc", DocType.TECH_PART, status="not_converted"))


def test_readable_file_has_no_note() -> None:
    """Понятный читаемый файл будет прочитан и замечаний не имеет."""
    item = check(record("а.xlsx", DocType.VOR, relevant=True))["а.xlsx"]
    assert item.will_read and item.usable
    assert item.note == "" and item.reason == ""


def test_unread_and_unknown_are_different() -> None:
    """Нечитаемый формат попадает в ``unread``, непонятный файл — в ``unknown``."""
    inv = Inventory(
        tender="t", created_at=datetime.now(), documents=[record("план.dwg"), record("часть.docx")]
    )
    found = check_composition(inv)
    assert [item.path for item in found.unread] == ["план.dwg"]
    assert not found.unread[0].usable
    assert "PDF" in found.unread[0].reason
    assert [item.path for item in found.unknown] == ["часть.docx"]
    assert found.unknown[0].note == UNKNOWN_NOTE


def test_converted_source_is_hidden() -> None:
    """Вместо преобразованного исходника показан только новый файл."""
    files = check(
        record("а.doc", DocType.TECH_PART, converted_to="а.docx"),
        record("а.docx", DocType.TECH_PART, converted_from="а.doc", relevant=True),
    )
    assert list(files) == ["а.docx"]


def test_archive_and_its_files() -> None:
    """Архив не читается сам, а путь его файла показан без служебной приставки."""
    files = check(
        record("том.zip", DocType.ARCHIVE),
        record("том__unpacked/а.xlsx", DocType.VOR, relevant=True),
    )
    assert not files["том.zip"].usable and not files["том.zip"].reason
    assert files["том__unpacked/а.xlsx"].title == "том/а.xlsx"


def test_duplicate_names_the_original() -> None:
    """У копии названо, чья она."""
    item = check(
        record("а.pdf", DocType.VOR, relevant=True),
        record("б.pdf", DocType.VOR, duplicate_of="а.pdf", duplicate_reason="same_hash"),
    )["б.pdf"]
    assert item.note == "Копия файла «а.pdf»"
    assert not item.will_read


@pytest.mark.parametrize(
    ("fields", "text"),
    [
        ({}, ""),
        ({"has_text_layer": False}, "Скан"),
        ({"scan_pages": [4]}, "Страница 4: скан"),
        ({"scan_pages": [4, 5, 6, 9]}, "Страницы 4–6, 9: скан"),
        ({"scan_pages": [1, 3, 5, 7]}, "Сканов страниц: 4"),
    ],
)
def test_scan_text(fields: dict[str, object], text: str) -> None:
    """Страницы сканов показаны промежутками, длинный список — числом."""
    assert scan_text(record("а.pdf", **fields)) == text


def test_doubtful_files() -> None:
    """Проверить просят то, откуда оборудование не взято, хотя могло быть."""
    section = DocType.PROJECT_SECTION
    files = check(
        record("а.pdf"),
        record("б.pdf", section, section="other"),
        record("в.pdf", section, section="heating", jobs_only=True, relevant=True, pages=9),
        record("г.pdf", section, section="heating", jobs_only=True, relevant=True, pages=2, scan_pages=[1, 2]),
        record("д.pdf", section, section="environment"),
        record("е.pdf", section, section="organization", jobs_only=True, relevant=True),
        record("ж.pdf", DocType.SPEC_DRAWING, section="heating", relevant=True),
        record("з.pdf", checked=True),
        record("и.pdf", duplicate_of="а.pdf", duplicate_reason="same_hash"),
        record("к.dwg"),
        record("л.pdf", DocType.ESTIMATE, jobs_only=True, relevant=True),
        record("н.xlsx", DocType.ESTIMATE, section="estimate", jobs_only=True, relevant=True),
        record("м.pdf", section, section="access", other_table_pages=[7, 8]),
    )
    doubts = {path: item.doubt for path, item in files.items() if item.doubt}
    assert list(doubts) == ["а.pdf", "б.pdf", "в.pdf", "г.pdf", "м.pdf"]
    assert doubts["м.pdf"].endswith("стр. 7–8")
    assert "не найдено" in doubts["в.pdf"] and "не читается" in doubts["г.pdf"]
    assert files["е.pdf"].search == "Ищем только работы и машины"
    assert files["л.pdf"].search == files["н.xlsx"].search == "Ищем только работы и машины"
    assert files["ж.pdf"].label == "Инженерные сети: отопление, вентиляция, тепловые сети"
    assert files["и.pdf"].search == ""
