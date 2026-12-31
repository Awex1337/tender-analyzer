"""Снимок двух подкаталогов тендера. Источник открывается только для чтения."""

from __future__ import annotations

import hashlib
import os
import stat
import unicodedata
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path

from tender.control.files import Directory, directory
from tender.ingest.names import is_service_path, shorten_name

DOCUMENTS = "документы с площадки"
CALCULATIONS = "расчеты"
CHANGED = "Во время импорта исходные файлы изменились. Повторите импорт."


def _stamp(info: os.stat_result) -> tuple[int, ...]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@dataclass
class Snapshot:
    folders: dict[str, str] = field(default_factory=dict)
    stamps: dict[Path, tuple[int, ...]] = field(default_factory=dict)
    service: list[str] = field(default_factory=list)
    documents: int = 0
    document_bytes: int = 0


def _folders(root: Directory) -> dict[str, str]:
    found = {}
    for name in sorted(os.listdir(root.fd)):
        key = " ".join(unicodedata.normalize("NFC", name).casefold().split())
        if key == "расчёты":
            key = CALCULATIONS
        if key not in (DOCUMENTS, CALCULATIONS):
            continue
        mode = os.stat(name, dir_fd=root.fd, follow_symlinks=False).st_mode
        if stat.S_ISLNK(mode):
            raise ValueError(f"Папка «{name}» не должна быть ссылкой.")
        if not stat.S_ISDIR(mode):
            if stat.S_ISREG(mode):
                continue
            raise ValueError(f"Вместо папки «{name}» обнаружен специальный файл.")
        if key in found:
            raise ValueError(f"Неоднозначный выбор папки «{key}» — «{found[key]}» и «{name}».")
        found[key] = name
    if DOCUMENTS not in found:
        raise ValueError("Нет папки «Документы с площадки».")
    return found


def _copy_file(src: Directory, name: str, info: os.stat_result, dst: Directory, saved: str) -> str:
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=src.fd)
    digest = hashlib.sha256()
    with os.fdopen(fd, "rb") as stream:
        if _stamp(os.fstat(fd)) != _stamp(info):
            raise ValueError(CHANGED)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        with os.fdopen(os.open(saved, flags, 0o600, dir_fd=dst.fd), "wb") as target:
            while chunk := stream.read(1024**2):
                digest.update(chunk)
                target.write(chunk)
            if target.tell() != info.st_size or _stamp(os.fstat(fd)) != _stamp(info):
                raise ValueError(CHANGED)
    return digest.hexdigest()


def _visit(
    src: Directory, relative: Path, snapshot: Snapshot, dst: Directory | None,
    hashes: dict[Path, str], *, documents: bool,
) -> None:
    snapshot.stamps[relative] = _stamp(os.fstat(src.fd))
    for name in sorted(os.listdir(src.fd)):
        key = relative / name
        if "\\" in name:
            raise ValueError(f"Недопустимый разделитель пути в имени «{name}».")
        if is_service_path(name):
            snapshot.service.append(str(key))
            continue
        info = os.stat(name, dir_fd=src.fd, follow_symlinks=False)
        # Для книг сохраняем точные пути, по которым М1-08в1 упорядочивает варианты.
        saved = shorten_name(name) if documents else name
        if stat.S_ISDIR(info.st_mode):
            with (
                directory(src.path / name, src) as child,
                dst.create(saved) if dst else nullcontext() as out,
            ):
                _visit(child, key, snapshot, out, hashes, documents=documents)
        elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
            snapshot.stamps[key] = _stamp(info)
            if documents:
                snapshot.documents += 1
                snapshot.document_bytes += info.st_size
            if dst is not None:
                hashes[dst.path / saved] = _copy_file(src, name, info, dst, saved)
        else:
            raise ValueError(f"Обнаружена ссылка или специальный файл «{key}».")
    src.confirm()
    if dst:
        dst.confirm()


def scan(
    source: Path, stage: Path | None = None, *, preview: bool = False,
) -> tuple[Snapshot, dict[Path, str]]:
    """Первый обход копирует, повторный проверяет состав, каталоги и метки файлов."""
    snapshot = Snapshot()
    hashes = {}
    with directory(source) as root:
        snapshot.folders = _folders(root)
        for key, target in ((DOCUMENTS, "raw"), (CALCULATIONS, "calculations")):
            name = snapshot.folders.get(key)
            if name is None:
                continue
            copy = stage is not None and not (preview and key == DOCUMENTS)
            with (
                directory(source / name, root) as src,
                directory(stage / target) if stage and copy else nullcontext() as dst,
            ):
                _visit(src, Path(name), snapshot, dst, hashes, documents=key == DOCUMENTS)
        root.confirm()
    return snapshot, hashes
