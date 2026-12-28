"""Согласование изменений каталогов между сеансами и процессами."""

import fcntl
import os
from collections.abc import Iterator
from contextlib import contextmanager

from tender.config import data_dir


@contextmanager
def storage_lock() -> Iterator[None]:
    """Один дескриптор на вход. Закрытие снимает блокировку и при аварии."""
    root = data_dir()
    root.mkdir(parents=True, exist_ok=True)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if (root / "queue").is_symlink():
            raise ValueError("Папка очереди не должна быть ссылкой")
        yield
    finally:
        os.close(fd)
