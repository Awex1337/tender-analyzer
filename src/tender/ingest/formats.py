"""Какие форматы файлов программа читает и что сказать об остальных."""

from __future__ import annotations

from pathlib import PurePosixPath

from tender.ingest.convert import CONVERT_MAP
from tender.ingest.names import is_service_path
from tender.ingest.unpack import ARCHIVE_EXTS

__all__ = ["READABLE_EXTS", "unreadable_text"]

#: Расширения, которые программа читает сама, конвертирует или распаковывает.
READABLE_EXTS = frozenset({".pdf", ".docx", ".xlsx", ".xlsm", *CONVERT_MAP, *ARCHIVE_EXTS})

# Чертёж AutoCAD: сам файл не читается, но его можно приложить в PDF.
_DWG_EXT = ".dwg"
_DWG_TEXT = "DWG не читается: приложите этот чертёж в PDF"

_NO_EXT_TEXT = "файл без расширения не читается"


def unreadable_text(path: str) -> str | None:
    """Почему файл не читается, или ``None`` для читаемых и служебных файлов.

    Args:
        path: Имя или путь файла; сам файл не открывается.

    Returns:
        Короткое объяснение по-русски либо ``None``.
    """
    ext = PurePosixPath(path).suffix.lower()
    if is_service_path(path) or ext in READABLE_EXTS:
        return None
    if ext == _DWG_EXT:
        return _DWG_TEXT
    return f"формат {ext} не читается" if ext else _NO_EXT_TEXT
