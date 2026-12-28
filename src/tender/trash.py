"""Корзина тендеров: удаление с возможностью вернуть, пока корзину не очистили.

Удалённый тендер переезжает целиком в ``<данные>/trash/<слаг>__<время>``:
документы с книгой, рабочая папка с перечнем и правками, эталон.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from tender.config import gold_dir, work_dir
from tender.edits import load_edits
from tender.ingest.names import is_service_path
from tender.jobs.queue import forget_jobs, stop_and_wait
from tender.storage_lock import storage_lock
from tender.workspace import TRASH_SEPARATOR, list_tenders, tenders_dir, trash_dir

__all__ = [
    "TrashItem",
    "delete_tender",
    "edit_count",
    "empty_trash",
    "list_trash",
    "restore_tender",
]

_INFO_NAME = "info.json"
_MOVING = "moving.json"
_ERASING = "erasing.json"
_MANUAL = "Перемещение не завершено. Сохраните копии данных в корзине и на месте тендера для ручного восстановления."
_LEFTOVER_NAME = "leftover"


@dataclass(frozen=True, slots=True)
class TrashItem:
    """Удалённый тендер: имя папки в корзине и сведения для показа."""

    name: str
    slug: str
    title: str
    deleted_at: datetime
    files: int
    edits: int
    erasing: bool = False
    inventory: dict[str, int] | None = None


def edit_count(slug: str) -> int:
    """Сколько ручных правок в перечне: изменённых и добавленных строк."""
    return _count(work_dir(slug))


def _count(work: Path) -> int:
    path = work / "edits.json"
    if work.parent.is_symlink() or work.is_symlink() or path.is_symlink():
        return 0
    try:
        edits = load_edits(path)
    except (OSError, ValueError):
        return 0
    return len(edits.rows) + sum(not item.deleted for item in edits.added) if edits is not None else 0


def _places(slug: str, folder: Path) -> list[tuple[Path, Path]]:
    """Где части тендера лежат и где они лежат в корзине."""
    return [
        (work_dir(slug), folder / "work"),
        (gold_dir() / f"{slug}.json", folder / "gold.json"),
        (tenders_dir() / slug, folder / "tender"),
    ]


def _present(path: Path) -> bool:
    """Только отсутствие, а не ошибка доступа, означает необязательную часть."""
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def _check_roots() -> None:
    for root in (trash_dir(), tenders_dir(), work_dir(""), gold_dir()):
        if root.is_symlink():
            raise ValueError(f"Папка «{root.name}» не должна быть ссылкой")


def _inventory(moves: list[tuple[Path, Path]], *, restoring: bool) -> dict[str, int]:
    """Относительные пути и размеры. Ссылки можно убрать, но нельзя активировать."""
    result: dict[str, int] = {}

    def visit(path: Path, key: str) -> None:
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode):
            if restoring or "/" not in key or key == "tender/raw":
                raise ValueError("Обнаружена символическая ссылка. Проверьте данные вручную")
            result[key] = -2
        elif stat.S_ISDIR(info.st_mode):
            result[key] = -1
            for child in path.iterdir():
                visit(child, f"{key}/{child.name}")
        elif stat.S_ISREG(info.st_mode):
            result[key] = info.st_size
        else:
            raise ValueError("Неизвестный тип файла. Проверьте данные вручную")

    for source, target in moves:
        visit(source, source.name if restoring else target.name)
    if (
        result.get("tender/raw") != -1
        or result.get("work", -1) != -1
        or result.get("gold.json", 0) < 0
    ):
        raise ValueError("Неполный комплект тендера. Проверьте данные вручную")
    return result


def _files(inventory: dict[str, int]) -> int:
    return sum(
        size >= 0 and key.startswith("tender/raw/")
        and not is_service_path(key.removeprefix("tender/raw/"))
        for key, size in inventory.items()
    )


def _move(source: Path, target: Path) -> None:
    # shutil.move при ошибке rename может начать копирование с удалением оригинала.
    target.parent.mkdir(parents=True, exist_ok=True)
    if _present(target):
        raise ValueError(f"Место «{target.name}» уже занято")
    source.rename(target)


def _move_all(moves: list[tuple[Path, Path]], folder: Path, *, restoring: bool) -> None:
    """До завершения всех переносов запись закрыта для возврата и очистки."""
    marker = folder / _MOVING
    info = folder / _INFO_NAME
    if restoring:
        _move(info, marker)
    # Намерение записываем ДО rename. Сигнал может прийти после системного
    # вызова, даже если Python ещё не получил управление из _move.
    attempted: list[tuple[Path, Path, os.stat_result]] = []
    try:
        for source, target in moves:
            attempted.append((source, target, source.lstat()))
            _move(source, target)
    except BaseException as error:
        failed = False
        for source, target, original in reversed(attempted):
            try:
                if _present(source) and os.path.samestat(source.lstat(), original):
                    continue
                if not os.path.samestat(target.lstat(), original):
                    failed = True
                    continue
                _move(target, source)
            except (OSError, ValueError):
                failed = True
        if failed:
            raise ValueError(f"{_MANUAL} Папка корзины «{folder.name}»") from error
        if restoring:
            _move(marker, info)
        else:
            marker.unlink()
            folder.rmdir()
        raise

    # Все данные на месте. После публикации/удаления маркера откат уже опасен.
    try:
        if restoring:
            marker.unlink()
        else:
            _move(marker, info)
    except OSError as error:
        raise ValueError(f"{_MANUAL} Папка корзины «{folder.name}»") from error


@storage_lock()
def delete_tender(slug: str) -> None:
    """Остановить обработку и убрать тендер в корзину."""
    _check_roots()
    info = next((item for item in list_tenders() if item.slug == slug), None)
    if info is None:
        raise ValueError("Тендер не найден или папка является ссылкой")
    if "\\" in slug:
        raise ValueError("Недопустимое имя папки тендера")
    if any(
        path.name.rpartition(TRASH_SEPARATOR)[0] == slug
        and (path.is_symlink() or _present(path / _MOVING))
        for path in trash_dir().glob("*")
    ):
        raise ValueError(_MANUAL)
    stop_and_wait(slug)
    now = datetime.now()
    folder = trash_dir() / f"{slug}{TRASH_SEPARATOR}{now:%Y%m%d-%H%M%S-%f}"
    moves = [(a, b) for a, b in _places(slug, folder) if _present(a)]
    inventory = _inventory(moves, restoring=False)
    data = {
        "slug": slug,
        "title": info.title,
        "deleted_at": now.isoformat(timespec="seconds"),
        "files": _files(inventory),
        "edits": edit_count(slug),
        "inventory": inventory,
    }
    folder.mkdir(parents=True)
    (folder / _MOVING).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    _move_all(moves, folder, restoring=False)


def _read_item(folder: Path) -> TrashItem | None:
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError("Недопустимая папка корзины")
    names = {path.name for path in folder.iterdir()}
    if names <= {_LEFTOVER_NAME}:
        return None
    if _MOVING in names:
        raise ValueError(_MANUAL)
    erasing = _ERASING in names
    path = folder / (_ERASING if erasing else _INFO_NAME)
    if path.is_symlink() or not path.is_file() or (erasing and _INFO_NAME in names):
        raise ValueError("Проверьте описание тендера")
    data = json.loads(path.read_text(encoding="utf-8"))
    slug = data["slug"]
    if (
        not isinstance(slug, str) or not slug or slug.startswith(".")
        or "/" in slug or "\\" in slug or "\x00" in slug
        or folder.name.rpartition(TRASH_SEPARATOR)[0] != slug
    ):
        raise ValueError("Имя тендера не совпадает с папкой корзины")
    date = datetime.fromisoformat(data["deleted_at"])
    if (
        date.tzinfo or not isinstance(data["title"], str) or not data["title"].strip()
        or any(type(data[k]) is not int or data[k] < 0 for k in ("files", "edits"))
        or ("inventory" in data and not isinstance(data["inventory"], dict))
    ):
        raise ValueError("Повреждено описание тендера")
    return TrashItem(folder.name, slug, data["title"], date, data["files"], data["edits"],
                     erasing, data.get("inventory"))


def list_trash(issues: list[str] | None = None) -> list[TrashItem]:
    """Не предлагать очистку записей с неизвестным состоянием."""
    items = []
    if trash_dir().is_symlink():
        if issues is not None:
            issues.append("Папка корзины является ссылкой. Проверьте каталог данных.")
        return []
    for folder in trash_dir().glob("*"):
        try:
            item = _read_item(folder)
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            if issues is not None:
                issues.append(f"Проверьте вручную папку корзины «{folder.name}». "
                              "Возврат и очистка этой записи заблокированы.")
            continue
        if item is not None:
            items.append(item)
    return sorted(items, key=lambda item: item.deleted_at, reverse=True)


@storage_lock()
def restore_tender(name: str) -> str:
    """Вернуть только полный комплект. Остатки из открытой вкладки сохранить отдельно."""
    _check_roots()
    item = next((item for item in list_trash() if item.name == name), None)
    if item is None:
        raise ValueError("Тендера нет в корзине или запись повреждена. Проверьте папку вручную")
    if item.erasing:
        raise ValueError("Начата необратимая очистка. Повторите очистку корзины")
    folder = trash_dir() / name
    work = work_dir(item.slug)
    places = _places(item.slug, folder)
    if any(_present(place) for place, _ in places if place != work):
        raise ValueError(f"Тендер с папкой «{item.slug}» уже есть, вернуть некуда")
    moves = [(kept, place) for place, kept in places if _present(kept)]
    inventory = _inventory(moves, restoring=True)
    if (
        (item.inventory is not None and inventory != item.inventory)
        or _files(inventory) != item.files
        or _count(folder / "work") != item.edits
    ):
        raise ValueError("Состав тендера изменился. Сохраните данные и проверьте корзину вручную")
    if _present(work):
        if work.is_symlink() or not work.is_dir():
            raise ValueError("Рабочая папка занята файлом или ссылкой")
        moves.insert(0, (work, folder / _LEFTOVER_NAME))
    _move_all(moves, folder, restoring=True)
    if not any(folder.iterdir()):
        folder.rmdir()
    return item.slug


def _erase(folder: Path, slug: str) -> None:
    """Необратимую фазу отмечаем перед первым удалением, включая старые записи."""
    marker = folder / _ERASING
    if not _present(marker):
        _move(folder / _INFO_NAME, marker)
    for path in folder.iterdir():
        if path == marker:
            continue
        if not path.is_symlink() and path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink()
    # При сбое очистки истории имя остаётся занятым до повторной попытки.
    if not _present(tenders_dir() / slug) and not any(
        other.name != folder.name and other.slug == slug for other in list_trash()
    ):
        forget_jobs(slug)
    marker.unlink()
    folder.rmdir()


@storage_lock()
def empty_trash(names: list[str]) -> None:
    """Стереть только подтверждённые записи, пропуская уже возвращённые."""
    _check_roots()
    failed: list[str] = []
    for item in list_trash():
        if item.name not in names:
            continue
        try:
            _erase(trash_dir() / item.name, item.slug)
        except (OSError, ValueError) as error:
            failed.append(f"«{item.title}»: {error}")
    if failed:
        raise ValueError(f"Не удалось стереть: {'; '.join(failed)}. Повторите очистку")
