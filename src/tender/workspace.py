"""Рабочие каталоги тендеров: список тендеров и создание нового.

Каталог тендера ``<data_dir>/tenders/<slug>`` содержит папку ``raw`` с
исходными файлами, необязательную книгу результата и ``tender.json``
с названием и датой создания. Новый тендер сначала собирается целиком
во временном каталоге ``.{slug}.tmp`` и только потом атомарно
переименовывается, поэтому сбой чтения книги не оставляет
недостроенного тендера.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import IO

from tender.config import data_dir, gold_dir, work_dir
from tender.gold import load_gold
from tender.jobs.queue import JobStatus, latest_status
from tender.schema import save_positions
from tender.storage_lock import active_folder, storage_lock
from tender.upload_paths import upload_paths

# Максимальная длина слага и запас для суффикса «-2», «-3» и т. п.
_SLUG_LIMIT = 60
_SLUG_SUFFIX_ROOM = 8

# Транслитерация русских букв; знак «»» и мягкие знаки дают пустую строку.
_TRANSLIT = {
    "а": "a",
    "б": "b",
    "в": "v",
    "г": "g",
    "д": "d",
    "е": "e",
    "ё": "e",
    "ж": "zh",
    "з": "z",
    "и": "i",
    "й": "y",
    "к": "k",
    "л": "l",
    "м": "m",
    "н": "n",
    "о": "o",
    "п": "p",
    "р": "r",
    "с": "s",
    "т": "t",
    "у": "u",
    "ф": "f",
    "х": "h",
    "ц": "ts",
    "ч": "ch",
    "ш": "sh",
    "щ": "sch",
    "ъ": "",
    "ы": "y",
    "ь": "",
    "э": "e",
    "ю": "yu",
    "я": "ya",
}

# Всё, кроме латиницы и цифр, считается разделителем слов.
_SLUG_BAD_RE = re.compile(r"[^a-z0-9]+")

# Имя файла книги результата тендера в каталоге эталонов.
_GOLD_SUFFIX = ".json"

# Разделяет слаг и время удаления в имени папки корзины; в слаге подчёркиваний нет.
TRASH_SEPARATOR = "__"

# Имя файла с описанием тендера внутри его каталога.
_INFO_NAME = "tender.json"

# Имя папки с исходными файлами тендера.
_RAW_NAME = "raw"

# Имя файла результата сборки в рабочем каталоге тендера.
_RESULT_NAME = "result.json"

# Имя файла книги результата рядом с ``raw``.
_BOOK_NAME = "book.xlsx"

# Имя файла с состоянием задачи в каталоге эталонов.
_STATUS_NAME = "status.json"

# Имя файла с журналом вызовов LLM в рабочем каталоге тендера.
_LOG_NAME = "llm.json"


def slugify(title: str) -> str:
    """Вернуть каталогобезопасный слаг по названию тендера.

    Название переводится в нижний регистр, русские буквы транслитерируются,
    группы не-буквенно-цифровых символов заменяются дефисами, результат
    обрезается до 60 символов. Пустой результат заменяется словом ``tender``.
    """
    text = title.lower()
    text = "".join(_TRANSLIT.get(char, char) for char in text)
    slug = _SLUG_BAD_RE.sub("-", text).strip("-")
    slug = slug[:_SLUG_LIMIT].strip("-")
    return slug or "tender"


@dataclass(frozen=True, slots=True)
class TenderInfo:
    """Сведения о каталоге тендера для списка."""

    slug: str
    title: str
    created_at: datetime
    has_result: bool
    has_gold: bool
    status: JobStatus | None


def tenders_dir() -> Path:
    """Каталог с каталогами тендеров."""
    return data_dir() / "tenders"


def trash_dir() -> Path:
    """Корзина: удалённые тендеры."""
    return data_dir() / "trash"


def _tmp_dir(slug: str) -> Path:
    """Временный каталог сборки тендера со слагом ``slug``."""
    return tenders_dir() / f".{slug}.tmp"


def _folder_mtime(path: Path) -> datetime:
    """Дата изменения каталога как ``datetime`` в местном времени."""
    try:
        stamp = path.stat().st_mtime
    except OSError:
        stamp = datetime.now().timestamp()
    return datetime.fromtimestamp(stamp)


def _read_info(path: Path) -> tuple[str, datetime]:
    """Прочитать ``tender.json``; при любой ошибке вернуть пустое название.

    Второй элемент кортежа — дата создания из файла либо ``None``, если файла
    нет или он не читается; тогда список берёт дату изменения каталога.
    """
    if path.is_symlink():
        return "", datetime.min
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "", datetime.min
    if not isinstance(data, dict):
        return "", datetime.min

    title = data.get("title")
    text = title.strip() if isinstance(title, str) else ""

    created: datetime | None = None
    raw_date = data.get("created_at")
    if isinstance(raw_date, str):
        try:
            created = datetime.fromisoformat(raw_date)
        except ValueError:
            created = None
    return text, created or datetime.min


def list_tenders() -> list[TenderInfo]:
    """Сведения о всех тендерах, от новых к старым.

    Каталог тендера — это папка с вложенной папкой ``raw``; папки, имя
    которых начинается с точки (временные), пропускаются.
    """
    folder = tenders_dir()
    if folder.is_symlink() or not folder.is_dir():
        return []

    result: list[TenderInfo] = []
    for path in folder.iterdir():
        if path.is_symlink() or not path.is_dir() or path.name.startswith("."):
            continue
        if (path / _RAW_NAME).is_symlink() or not (path / _RAW_NAME).is_dir():
            continue

        slug = path.name
        title, created = _read_info(path / _INFO_NAME)
        if not title:
            title = slug
        if created == datetime.min:
            created = _folder_mtime(path)

        result.append(
            TenderInfo(
                slug=slug,
                title=title,
                created_at=created,
                has_result=(work_dir(slug) / _RESULT_NAME).is_file(),
                has_gold=(gold_dir() / f"{slug}{_GOLD_SUFFIX}").is_file(),
                status=latest_status(slug),
            )
        )

    result.sort(key=lambda info: info.created_at, reverse=True)
    return result


def require_tender(slug: str) -> None:
    """Отказать, если тендера уже нет: например, его удалили в другой вкладке."""
    active_folder(slug)


def _trashed_slugs() -> set[str]:
    for root in (tenders_dir(), trash_dir(), gold_dir(), work_dir("")):
        if root.is_symlink():
            raise ValueError("Каталог данных не должен быть ссылкой")
    try:
        return {p.name.rpartition(TRASH_SEPARATOR)[0] for p in trash_dir().iterdir()}
    except FileNotFoundError:
        return set()


def _taken(slug: str, trashed: set[str]) -> bool:
    if slug in trashed:
        return True
    for path in (tenders_dir() / slug, work_dir(slug), gold_dir() / f"{slug}.json"):
        try:
            path.lstat()
        except FileNotFoundError:
            continue
        return True
    return False


def require_free_slug(slug: str) -> None:
    """Для импорта папки совпадение имён требует отказа, без автонумерации."""
    if _taken(slug, _trashed_slugs()):
        raise ValueError(f"Имя «{slug}» уже занято. Проверьте тендеры и корзину.")


def _unique_slug(slug: str) -> str:
    """Свободный слаг для ручного создания с учётом имён в корзине."""
    trashed = _trashed_slugs()
    if not _taken(slug, trashed):
        return slug
    for number in range(2, _SLUG_LIMIT + _SLUG_SUFFIX_ROOM):
        candidate = f"{slug}-{number}"
        if not _taken(candidate, trashed):
            return candidate
    raise ValueError(f"не удалось подобрать имя каталога для «{slug}»")


def save_file(target: Path, stream: IO[bytes]) -> None:
    """Скопировать бинарный поток в файл ``target``, начиная с первого байта."""
    stream.seek(0)
    with target.open("wb") as out:
        shutil.copyfileobj(stream, out)


def _read_book(path: Path, slug: str) -> object:
    """Прочитать книгу результата; любую ошибку превратить в ``ValueError``."""
    try:
        return load_gold(path, slug)
    except Exception as error:  # noqa: BLE001 — книга пользователя любого происхождения
        raise ValueError(f"не удалось прочитать книгу «{path.name}»: {error}") from error


def write_tender_info(folder: Path, name: str) -> None:
    """Записать название и дату в новый, ещё не опубликованный каталог."""
    (folder / _INFO_NAME).write_text(
        json.dumps(
            {"title": name, "created_at": datetime.now().isoformat(timespec="seconds")},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


@storage_lock()
def create_tender(
    title: str,
    files: list[tuple[str, IO[bytes]]],
    book: tuple[str, IO[bytes]] | None = None,
) -> str:
    """Создать каталог тендера и вернуть его слаг.

    ``files`` — пары «имя файла, бинарный поток», ``book`` — такая же пара
    для книги результата. Подпапки из имён файлов сохраняются внутри ``raw``,
    служебные файлы пропускаются. Всё пишется во временный каталог и только потом
    переименовывается; при любой ошибке временный каталог удаляется.
    """
    name = title.strip()
    if not name:
        raise ValueError("Введите название тендера")
    if not files:
        raise ValueError("Добавьте файлы тендера")

    paths = upload_paths([file_name for file_name, _ in files])
    if not any(paths):
        raise ValueError("Добавьте файлы тендера")

    slug = _unique_slug(slugify(name))
    tmp = _tmp_dir(slug)
    shutil.rmtree(tmp, ignore_errors=True)

    try:
        raw = tmp / _RAW_NAME
        raw.mkdir(parents=True)

        for path, (_, stream) in zip(paths, files, strict=True):
            if path is None:
                continue
            target = raw / path
            target.parent.mkdir(parents=True, exist_ok=True)
            save_file(target, stream)

        if book is not None:
            book_name, book_stream = book
            book_path = tmp / _base_name(book_name)
            save_file(book_path, book_stream)
            # Книга читается до переименования: битая книга не создаёт тендер.
            positions = _read_book(book_path, slug)

        write_tender_info(tmp, name)
        os.replace(tmp, tenders_dir() / slug)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise

    if book is not None:
        save_positions(gold_dir() / f"{slug}{_GOLD_SUFFIX}", positions)
    return slug


@storage_lock()
def rename_tender(slug: str, title: str) -> None:
    """Сменить название тендера; папка и дата создания остаются прежними."""
    name = title.strip()
    if not name:
        raise ValueError("Введите название тендера")
    require_tender(slug)
    folder = tenders_dir() / slug
    path = folder / _INFO_NAME
    _, created = _read_info(path)
    if created == datetime.min:
        created = _folder_mtime(folder)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps(
            {"title": name, "created_at": created.isoformat(timespec="seconds")},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    os.replace(tmp, path)


def _base_name(name: str) -> str:
    """Последняя часть пути: отбрасывает всё до ``/`` и ``\\`` включительно."""
    return re.split(r"[/\\]", name)[-1]
