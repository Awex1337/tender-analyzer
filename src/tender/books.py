"""Поиск книг сметчика «Расчет» среди файлов тендера.

Книга узнаётся по листу «Мат», а не по имени файла: по слову «расчет» опись
относит файл к справочным документам.
"""

from __future__ import annotations

from pathlib import Path

from tender.config import work_dir
from tender.gold import load_gold
from tender.ingest.inventory import sha256_file
from tender.ingest.names import is_service_path
from tender.ingest.textinfo import is_answer_book
from tender.workspace import tenders_dir

__all__ = ["check_book", "comparison_books", "find_books", "is_book", "old_books"]

# Старый формат книги: рядом с ``raw`` программа его не конвертирует.
_OLD_BOOK_EXT = ".xls"


def is_book(path: Path) -> bool:
    """True, когда ``path`` — книга с листом «Мат»; нечитаемый файл — не книга."""
    try:
        return is_answer_book(path)
    except Exception:  # noqa: BLE001 - файл пользователя любого происхождения
        return False


def check_book(path: Path, slug: str) -> str | None:
    """Почему книга не годится для сверки, или ``None``, если она читается."""
    try:
        load_gold(path, slug)
    except Exception as error:  # noqa: BLE001 - файл пользователя любого происхождения
        return str(error) or type(error).__name__
    return None


def _files(folder: Path, recursive: bool) -> list[Path]:
    """Файлы папки по алфавиту, без служебных; нет папки — нет файлов."""
    if not folder.is_dir():
        return []
    found = folder.rglob("*") if recursive else folder.iterdir()
    return sorted(
        path
        for path in found
        if path.is_file() and not is_service_path(path.relative_to(folder).as_posix())
    )


def find_books(slug: str) -> list[Path]:
    """Книги сметчика тендера: рядом с ``raw``, внутри него и среди рабочих файлов.

    В рабочих файлах лежат книги из архивов и старые ``.xls``, превращённые при
    обработке в ``.xlsx``. Одинаковые по содержимому книги возвращаются один раз.

    Args:
        slug: Имя тендера.

    Returns:
        Пути книг в порядке поиска.
    """
    folder = tenders_dir() / slug
    candidates = [
        *_files(folder, recursive=False),
        *_files(folder / "raw", recursive=True),
        *_files(work_dir(slug) / "files", recursive=True),
    ]
    seen: set[str] = set()
    result: list[Path] = []
    for path in candidates:
        if not is_book(path):
            continue
        digest = sha256_file(path)
        if digest not in seen:
            seen.add(digest)
            result.append(path)
    return result


def comparison_books(slug: str) -> list[Path]:
    """Файлы книги, с которой сверяется тендер.

    Программа хранит книгу рядом с ``raw``. Если там её нет, книгу могли взять
    для сверки из документов тендера, тогда возвращаются найденные в них.
    """
    beside = [path for path in _files(tenders_dir() / slug, recursive=False) if is_book(path)]
    return beside or find_books(slug)


def old_books(slug: str) -> list[Path]:
    """Файлы ``.xls`` рядом с ``raw``: чтобы взять их для сверки, нужен ``.xlsx``."""
    return [
        path
        for path in _files(tenders_dir() / slug, recursive=False)
        if path.suffix.lower() == _OLD_BOOK_EXT
    ]
