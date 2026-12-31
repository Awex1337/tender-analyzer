"""Согласование изменений каталогов между сеансами и процессами."""

import fcntl
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from tender.config import data_dir

_local = threading.local()


@contextmanager
def storage_lock(*, root: Path | None = None) -> Iterator[None]:
    """По умолчанию блокируем текущее хранилище, для экспорта — целевое."""
    if root is None:
        root = data_dir()
    key = (os.getpid(), root)
    owner = getattr(_local, "owner", None)
    if owner is not None and owner[0] == key[0]:
        # Один каталог может быть указан относительным путём или через ссылку.
        if owner != key and not root.samefile(owner[1]):
            raise ValueError("Нельзя одновременно блокировать два хранилища.")
        yield
        return
    root.mkdir(parents=True, exist_ok=True)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if (root / "queue").is_symlink():
            raise ValueError("Папка очереди не должна быть ссылкой")
        _local.owner = key
        yield
    finally:
        _local.owner = None
        os.close(fd)


def active_folder(slug: str) -> Path:
    """Проверять под общей блокировкой непосредственно перед изменением."""
    root = data_dir() / "tenders"
    folder = root / slug
    raw = folder / "raw"
    if (
        not slug or slug.startswith(".") or Path(slug).name != slug or "\\" in slug
        or root.is_symlink() or folder.is_symlink() or raw.is_symlink() or not raw.is_dir()
    ):
        raise ValueError("Тендер удалён или недоступен. Обновите список тендеров")
    return folder


@contextmanager
def processing_lock(slug: str) -> Iterator[int | None]:
    """Блокировка папки на время обработки. Никогда не ждать под общей блокировкой."""
    fd = os.open(active_folder(slug), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield None
        else:
            yield fd
    finally:
        os.close(fd)


@contextmanager
def inventory_lock(work: Path) -> Iterator[None]:
    """Исключить смену рабочих копий во время извлечения и записи его результатов.

    Блокируем work/<slug>, а не папку исходников, которую уже держит воркер.
    Не ждём освобождения даже при вызове из-под общей блокировки хранилища.
    """
    fd = os.open(work, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("Комплект документов занят. Дождитесь окончания операции и повторите.") from error
        yield
    finally:
        os.close(fd)
