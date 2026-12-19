"""Извлечение начала текста документа и признаки книги расчёта.

Модуль состоит из чистых функций чтения: он ничего не записывает на диск и не
держит глобального состояния. Ошибки чтения библиотек не перехватываются —
вызывающий код сам решает, что с ними делать.
"""

from __future__ import annotations

from pathlib import Path

import openpyxl
import pdfplumber
from docx import Document

__all__ = ["extract_head", "is_answer_book", "xlsx_sheet_names"]

# Расширения книг расчёта: лист «Мат» ищется только в них.
_BOOK_EXTS = frozenset({".xlsx", ".xlsm"})

# Префиксы листа эталонной сметы; регистр важен, поэтому варианты перечислены явно.
_MAT_PREFIXES = ("Мат", "мат")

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
        True при расширении книги и листе с именем, начинающимся с «Мат».
    """
    target = Path(path)
    if target.suffix.lower() not in _BOOK_EXTS:
        return False
    return any(
        name.startswith(_MAT_PREFIXES) for name in xlsx_sheet_names(target)
    )


def _docx_head(path: Path) -> str:
    """Абзацы документа, затем содержимое ячеек всех его таблиц."""
    document = Document(str(path))
    parts = [paragraph.text for paragraph in document.paragraphs if paragraph.text.strip()]

    for table in document.tables:
        for row in table.rows:
            for cell in row.cells:
                text = cell.text.strip()
                # Соседние ячейки часто ссылаются на одну и ту же область, поэтому
                # подряд идущие повторы отбрасываются.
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


def extract_head(path: Path, limit: int = _DEFAULT_LIMIT) -> str:
    """Начало текстового содержимого ``path`` длиной не более ``limit`` символов.

    Способ чтения выбирается по расширению: ``.docx`` — python-docx, ``.xlsx`` и
    ``.xlsm`` — openpyxl, ``.pdf`` — pdfplumber. Прочие расширения текстом не
    считаются.

    Args:
        path: Путь к документу пакета тендера.
        limit: Максимальное число символов в результате.

    Returns:
        Голова текста; пустая строка для неподдерживаемых расширений.

    Raises:
        OSError: Файл не существует или не читается.
        Exception: Ошибки парсинга библиотеки propagируются как есть.
    """
    target = Path(path)
    suffix = target.suffix.lower()

    if suffix == ".docx":
        text = _docx_head(target)
    elif suffix in _BOOK_EXTS:
        text = _xlsx_head(target)
    elif suffix == ".pdf":
        text = _pdf_head(target)
    else:
        return ""

    return text[:limit]
