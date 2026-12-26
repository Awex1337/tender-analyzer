"""Корзина тендеров: удаление с возможностью вернуть, пока корзину не очистили.

Удалённый тендер переезжает целиком в ``<данные>/trash/<слаг>__<время>``:
документы с книгой, рабочая папка с перечнем и правками, эталон.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from tender.config import gold_dir, work_dir
from tender.edits import load_edits
from tender.jobs.queue import forget_jobs, stop_and_wait
from tender.tender_files import raw_files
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


def edit_count(slug: str) -> int:
    """Сколько ручных правок в перечне: изменённых и добавленных строк."""
    try:
        edits = load_edits(work_dir(slug) / "edits.json")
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


def _move_all(moves: list[tuple[Path, Path]]) -> None:
    """Переместить всё или ничего: при сбое сделанное возвращается."""
    done: list[tuple[Path, Path]] = []
    try:
        for source, target in moves:
            if not source.exists():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(source, target)
            done.append((source, target))
    except BaseException:
        for source, target in reversed(done):
            shutil.move(target, source)
        raise


def delete_tender(slug: str) -> None:
    """Остановить обработку и убрать тендер в корзину."""
    info = next((item for item in list_tenders() if item.slug == slug), None)
    if info is None:
        raise ValueError("Тендер не найден")
    stop_and_wait(slug)

    now = datetime.now()
    folder = trash_dir() / f"{slug}{TRASH_SEPARATOR}{now:%Y%m%d-%H%M%S-%f}"
    folder.mkdir(parents=True)
    (folder / _INFO_NAME).write_text(
        json.dumps(
            {
                "slug": slug,
                "title": info.title,
                "deleted_at": now.isoformat(timespec="seconds"),
                "files": len(raw_files(slug)),
                "edits": edit_count(slug),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    try:
        _move_all(_places(slug, folder))
    except BaseException:
        # Части тендера уже возвращены на место, в папке осталось только описание.
        (folder / _INFO_NAME).unlink(missing_ok=True)
        folder.rmdir()
        raise


def list_trash() -> list[TrashItem]:
    """Тендеры в корзине, сначала удалённые последними."""
    items: list[TrashItem] = []
    for path in trash_dir().glob(f"*/{_INFO_NAME}"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            items.append(
                TrashItem(
                    name=path.parent.name,
                    slug=str(data["slug"]),
                    title=str(data["title"]),
                    deleted_at=datetime.fromisoformat(data["deleted_at"]),
                    files=int(data["files"]),
                    edits=int(data["edits"]),
                )
            )
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return sorted(items, key=lambda item: item.deleted_at, reverse=True)


def restore_tender(name: str) -> str:
    """Вернуть тендер из корзины на прежнее место; вернуть его слаг.

    Рабочая папка без самого тендера место не занимает: такую могла оставить
    вкладка, открытая до удаления. Она переезжает в корзину и остаётся там.
    """
    item = next((item for item in list_trash() if item.name == name), None)
    if item is None:
        raise ValueError("Тендера нет в корзине")
    folder = trash_dir() / name
    moves = [(kept, place) for place, kept in _places(item.slug, folder)]
    work = work_dir(item.slug)
    leftover = work.exists() and not (tenders_dir() / item.slug).exists()
    if any(
        kept.exists() and place.exists() and not (leftover and place == work)
        for kept, place in moves
    ):
        raise ValueError(f"Тендер с папкой «{item.slug}» уже есть, вернуть некуда")
    if leftover:
        moves.insert(0, (work, folder / _LEFTOVER_NAME))
    _move_all(moves)
    (folder / _INFO_NAME).unlink()
    if not any(folder.iterdir()):
        folder.rmdir()
    return item.slug


def _erase(folder: Path) -> None:
    """Стереть папку удалённого тендера; описание последним.

    Если что-то не стёрлось, тендер остаётся в списке и очистку можно повторить.
    """
    for path in folder.iterdir():
        if path.name == _INFO_NAME:
            continue
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink()
    (folder / _INFO_NAME).unlink()
    folder.rmdir()


def empty_trash(names: list[str]) -> None:
    """Стереть тендеры ``names`` из корзины навсегда.

    Стираются только перечисленные: тендер, который попал в корзину после
    вопроса пользователю, остаётся. Уже возвращённые и стёртые пропускаются.

    Raises:
        ValueError: Часть тендеров стереть не удалось; остальные стёрты.
    """
    failed: list[str] = []
    for item in list_trash():
        if item.name not in names:
            continue
        try:
            _erase(trash_dir() / item.name)
        except OSError as error:
            failed.append(f"«{item.title}»: {error}")
            continue
        # Имя тендера освободилось: новый не должен получить чужую обработку.
        if not (tenders_dir() / item.slug).exists() and all(
            other.slug != item.slug for other in list_trash()
        ):
            forget_jobs(item.slug)
    if failed:
        raise ValueError(f"Не удалось стереть: {'; '.join(failed)}")
