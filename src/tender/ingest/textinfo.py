"""Извлечение начала текста документа и признаки книги расчёта.

Модуль состоит из чистых функций чтения: он ничего не записывает на диск и не
держит глобального состояния. При частичном чтении таблицы Word ошибки передаются
вместе с доступным текстом. Ошибки открытия файла обрабатывает вызывающий код.
"""

from __future__ import annotations

from pathlib import Path

import openpyxl
import pdfplumber
from docx import Document

from tender.gold import mat_sheets
from tender.ingest.docx_grid import grid_rows

__all__ = ["extract_head", "is_answer_book", "xlsx_sheet_names"]

# Расширения книг расчёта: лист «Мат» ищется только в них.
_BOOK_EXTS = frozenset({".xlsx", ".xlsm"})

# Сколько строк каждого листа книги читать при извлечении головы.
_MAX_ROWS = 40

# Сколько первых страниц PDF читать при извлечении головы.
_MAX_PAGES = 2

# Сколько символов головы текста возвращать по умолчанию.
_DEFAULT_LIMIT = 3000


def xlsx_sheet_names(path: Path) -> list[str]:
    """Имена листов книги ``path`` в порядке их следования.

    Книга открывается в режиме ``read_only`` и закрывается в ``finally``, поэтому
    файловый дескриптор не остаётся открытым ни при успехе, ни при ошибке.

    Args:
        path: Путь к книге ``.xlsx``/``.xlsm``.

    Returns:
        Список имён листов.
    """
    book = openpyxl.load_workbook(path, read_only=True)
    try:
        return list(book.sheetnames)
    finally:
        book.close()


def is_answer_book(path: Path) -> bool:
    """True, когда ``path`` — книга расчёта с листом «Мат».

    Проверка выполняется только для расширений :data:`_BOOK_EXTS`; для прочих
    расширений книга не читается и возвращается ``False``.

    Args:
        path: Путь к любому файлу пакета тендера.

    Returns:
        True при расширении книги и листе «Мат» (правило :func:`tender.gold.mat_sheets`).
    """
    target = Path(path)
    if target.suffix.lower() not in _BOOK_EXTS:
        return False
    return bool(mat_sheets(xlsx_sheet_names(target)))


def _docx_head(path: Path, warnings: list[str] | None = None) -> str:
    """Абзацы документа, затем содержимое ячеек всех его таблиц."""
    if warnings is None:
        warnings = []
    document = Document(str(path))
    parts = [paragraph.text for paragraph in document.paragraphs if paragraph.text.strip()]

    for number, table in enumerate(document.tables, 1):
        for row in grid_rows(table, number, warnings):
            for cell in row.unplaced or row.cells:
                text = cell.strip()
                # Сохраняем прежнее исключение подряд идущих повторов.
                if text and (not parts or parts[-1] != text):
                    parts.append(text)

    return "\n".join(parts)


def _xlsx_head(path: Path) -> str:
    """Начало каждой строки первых :data:`_MAX_ROWS` строк каждого листа."""
    book = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        parts: list[str] = []
        for sheet in book.worksheets:
            for row in sheet.iter_rows(max_row=_MAX_ROWS, values_only=True):
                for value in row:
                    if value is None or value == "":
                        continue
                    parts.append(str(value))
        return "\n".join(parts)
    finally:
        book.close()


def _pdf_head(path: Path) -> str:
    """Текст первых :data:`_MAX_PAGES` страниц документа."""
    parts: list[str] = []
    with pdfplumber.open(str(path)) as pdf:
        for page in pdf.pages[:_MAX_PAGES]:
            text = page.extract_text() or ""
            if text.strip():
                parts.append(text)
    return "\n".join(parts)


def extract_head(
    path: Path, limit: int = _DEFAULT_LIMIT, *, warnings: list[str] | None = None
) -> str:
    """Начало текстового содержимого ``path`` длиной не более ``limit`` символов.

    Способ чтения выбирается по расширению: ``.docx`` — python-docx, ``.xlsx`` и
    ``.xlsm`` — openpyxl, ``.pdf`` — pdfplumber. Прочие расширения текстом не
    считаются.

    Args:
        path: Путь к документу пакета тендера.
        limit: Максимальное число символов в результате.
        warnings: Куда записать ошибки отдельных ячеек и строк Word.

    Returns:
        Голова текста; пустая строка для неподдерживаемых расширений.

    Raises:
        OSError: Файл не существует или не читается.
        Exception: Ошибки парсинга библиотеки propagируются как есть.
    """
    target = Path(path)
    suffix = target.suffix.lower()

    if suffix == ".docx":
        text = _docx_head(target, warnings)
    elif suffix in _BOOK_EXTS:
        text = _xlsx_head(target)
    elif suffix == ".pdf":
        text = _pdf_head(target)
    else:
        return ""

    return text[:limit]
