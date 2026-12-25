"""Показ места в документе, откуда взята позиция."""

from __future__ import annotations

import io
from dataclasses import dataclass
from pathlib import Path
from threading import Lock

from docx.table import Table
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from tender.extract.docx_tables import _aligned_rows
from tender.pdf.ocr import render_page

_TBL_SUFFIX = "}tbl"

# pdfium нельзя вызывать из двух потоков сразу, а у каждого открытого окна свой поток.
_PDFIUM = Lock()

# Качество JPEG при просмотре: сканы весят в разы меньше, чем в PNG.
_JPEG_QUALITY = 85


@dataclass(slots=True)
class TablePreview:
    """Фрагмент таблицы вокруг нужной строки."""

    header: list[str]
    rows: list[list[str]]
    numbers: list[int]
    highlight: int


def document_path(wd: Path, file: str) -> Path | None:
    """Путь к файлу пакета; None, если он вне каталога files или его нет."""
    root = (wd / "files").resolve()
    path = (root / file).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        return None
    return path


def _docx_tables(document) -> list[Table]:
    """Таблицы среди прямых потомков body, в порядке документа."""
    return [
        Table(element, document)
        for element in document.element.body.iterchildren()
        if element.tag.endswith(_TBL_SUFFIX)
    ]


def docx_table(path: Path, table: int, row: int, around: int = 5) -> TablePreview | None:
    """Строка таблицы docx и соседние строки; None, если таблицы или строки нет."""
    if table < 1 or row < 1:
        return None
    from docx import Document

    document = Document(str(path))
    tables = _docx_tables(document)
    if table > len(tables):
        return None
    rows = _aligned_rows(tables[table - 1])
    if row > len(rows):
        return None
    if row == 1:
        start, stop = 1, min(len(rows), 1 + around)
    else:
        start, stop = max(2, row - around), min(len(rows), row + around)
    shown = rows[start - 1 : stop]
    return TablePreview(
        header=rows[0],
        rows=shown,
        numbers=list(range(start, stop + 1)),
        highlight=row,
    )


def xlsx_rows(path: Path, sheet: str, row: int, around: int = 5) -> TablePreview | None:
    """Строка листа xlsx и соседние строки; None, если листа или строки нет."""
    if row < 1:
        return None
    book = load_workbook(path, data_only=True, read_only=True)
    try:
        if sheet not in book.sheetnames:
            return None
        ws = book[sheet]
        if ws.max_row is not None and ws.max_row < row:
            return None
        start = max(1, row - around)
        stop = row + around
        raw: list[list[str]] = [
            ["" if v is None else str(v) for v in values]
            for values in ws.iter_rows(min_row=start, max_row=stop, values_only=True)
        ]
    finally:
        book.close()
    if not raw:
        return None
    width = max(len(values) for values in raw)
    raw = [values + [""] * (width - len(values)) for values in raw]
    keep = [i for i in range(width) if any(values[i] for values in raw)]
    if not keep:
        return None
    rows = [[values[i] for i in keep] for values in raw]
    return TablePreview(
        header=[get_column_letter(i + 1) for i in keep],
        rows=rows,
        numbers=list(range(start, start + len(rows))),
        highlight=row,
    )


def pdf_page(path: Path, page: int, dpi: int = 110) -> bytes:
    """Страница pdf как PNG-байты."""
    with _PDFIUM:
        image, _scale = render_page(path, page, dpi)
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format="PNG")
    return buffer.getvalue()


def pdf_page_count(path: Path) -> int:
    """Сколько страниц в pdf."""
    import pypdfium2 as pdfium

    with _PDFIUM:
        pdf = pdfium.PdfDocument(str(path))
        try:
            return len(pdf)
        finally:
            pdf.close()


def pdf_sheet(path: Path, page: int, width: int) -> bytes:
    """Страница pdf как JPEG шириной ``width`` точек, какого бы размера ни был лист."""
    import pypdfium2 as pdfium

    with _PDFIUM:
        pdf = pdfium.PdfDocument(str(path))
        try:
            sheet = pdf[page - 1]
            image = sheet.render(scale=width / sheet.get_width()).to_pil()
            sheet.close()
        finally:
            pdf.close()
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format="JPEG", quality=_JPEG_QUALITY)
    return buffer.getvalue()
