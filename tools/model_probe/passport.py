"""Текст для паспорта объекта: список документов, оглавления, начало записки и задания."""

from __future__ import annotations

import re
from pathlib import Path

import pypdfium2 as pdfium
from docx import Document

from tender.ingest.inventory import DocType, DocumentRecord, Inventory

_FIRST_PAGES = 12
_TITLE_CHARS = 220
_MAIN_CHARS = 9000
_LIMIT = 16000

#: Доля русских букв, ниже которой текст страницы считается нечитаемым (испорченный шрифт).
_READABLE = 0.6

_EXPLANATORY_RE = re.compile(r"пояснительная\s+записка", re.IGNORECASE)
_SECTION_RE = re.compile(r"(?:раздел|подраздел|часть)\s*\d", re.IGNORECASE)
#: Графы штампа и номера, которые повторяются на каждом листе.
_STAMP_RE = re.compile(r"\W*(?:.{0,3}|согласовано|(?:взам|инв\b|подп|изм\b|кол\.?\s*уч|\d+ - зам).*)\W*", re.IGNORECASE)
_TYPES = (DocType.TECH_PART, DocType.PROJECT_SECTION, DocType.SPEC_DRAWING)


def _pdf_pages(path: Path) -> list[str]:
    """Текст первых страниц PDF."""
    document = pdfium.PdfDocument(str(path))
    try:
        count = min(len(document), _FIRST_PAGES)
        return [document[index].get_textpage().get_text_range() for index in range(count)]
    finally:
        document.close()


def _docx_pages(path: Path) -> list[str]:
    """Абзацы Word одним куском."""
    return ["\n".join(p.text for p in Document(str(path)).paragraphs if p.text.strip())]


def _pages(path: Path) -> list[str]:
    """Начало документа; нечитаемый файл даёт пустой список."""
    reader = {".pdf": _pdf_pages, ".docx": _docx_pages}.get(path.suffix.lower())
    if reader is None or not path.is_file():
        return []
    try:
        pages = reader(path)
    except (OSError, ValueError, KeyError, pdfium.PdfiumError):
        return []
    return [text for page in pages if _is_readable(text := _tidy(page))]


def _tidy(page: str) -> str:
    """Страница без штампа, точек оглавления и лишних пробелов."""
    lines = (re.sub(r"\s+", " ", re.sub(r"\.{4,}", " ", line)).strip() for line in page.splitlines())
    return "\n".join(line for line in lines if not _STAMP_RE.fullmatch(line))


def _is_readable(text: str) -> bool:
    """На странице есть слова, и написаны они русскими буквами."""
    letters = [char for char in text.lower() if char.isalpha()]
    russian = sum("а" <= char <= "я" or char == "ё" for char in letters)
    return bool(letters) and russian / len(letters) >= _READABLE


def _is_main(record: DocumentRecord, pages: list[str]) -> bool:
    """Записка или техническая часть: из них берётся больше текста."""
    if record.doc_type is DocType.TECH_PART:
        return True
    return bool(_EXPLANATORY_RE.search(" ".join(pages[:2])))


def about_tender(inventory: Inventory, files: Path) -> str:
    """Собрать текст, по которому модель составит паспорт объекта."""
    records = [r for r in inventory.documents if not r.duplicate_of and not r.converted_to]
    names = "\n".join(f"- {record.path}" for record in records)
    main: list[str] = []
    titles: list[str] = []
    for record in records:
        if record.doc_type not in _TYPES:
            continue
        pages = _pages(files / record.path)
        if not pages:
            continue
        if _is_main(record, pages):
            main.append(f"## Начало документа «{record.path}»\n" + "\n".join(pages)[:_MAIN_CHARS])
        elif section := _SECTION_RE.search(pages[0]):
            start = section.start()
            titles.append(f"- {record.path}: {pages[0][start : start + _TITLE_CHARS]}")
    parts = [f"## Документы\n{names}", *main]
    if titles:
        parts.append("## Разделы проекта по титулам\n" + "\n".join(titles))
    return "\n\n".join(parts)[:_LIMIT]
