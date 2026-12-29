"""Документы готового тендера: добавить, убрать, вернуть, заменить книгу.

Сырьё лежит в ``raw``. Убранный файл не стирается, а переезжает в папку
``removed`` рядом, поэтому его можно вернуть. Перечень и ручные правки эти
действия не трогают: они изменятся только при новой обработке.
"""

from __future__ import annotations

import json
import os
import shutil
from datetime import datetime
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from typing import IO

from tender.books import is_book
from tender.config import gold_dir, work_dir
from tender.gold import load_gold
from tender.ingest.inventory import load_inventory, sha256_file
from tender.ingest.names import is_service_path
from tender.ingest.overrides import (
    OVERRIDES_NAME,
    DocOverride,
    load_overrides,
    save_overrides,
    source_hashes,
)
from tender.ingest.unpack import (
    ARCHIVE_EXTS,
    EXTERNAL_SUCCESS,
    TARGET_CONFLICT,
    UNPACKED_SUFFIX,
    unpack_all,
)
from tender.schema import save_positions
from tender.storage_lock import storage_lock
from tender.upload_paths import upload_paths
from tender.workspace import save_file, tenders_dir

__all__ = [
    "add_documents",
    "raw_files",
    "remove_document",
    "removed_files",
    "replace_book",
    "restore_document",
]

_REMOVED_NAME = "removed"
_ARCHIVES_NAME = "removed-archives"
_BOOKS_NAME = "old-books"

# Типы убранных файлов, заданные вручную: файл в ``removed`` — его прежние пути и правка.
_REMOVED_TYPES_NAME = "removed.overrides.json"


def _raw(slug: str) -> Path:
    return tenders_dir() / slug / "raw"


def _listed(folder: Path) -> list[str]:
    """Файлы папки со вложенными, без служебных; пути через ``/``."""
    if not folder.is_dir():
        return []
    paths = (p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())
    return sorted(path for path in paths if not is_service_path(path))


def raw_files(slug: str) -> list[str]:
    """Загруженные файлы тендера."""
    return _listed(_raw(slug))


def removed_files(slug: str) -> list[str]:
    """Убранные файлы, которые можно вернуть."""
    return _listed(tenders_dir() / slug / _REMOVED_NAME)


def _free(target: Path) -> Path:
    """Свободный путь: ``а.pdf``, ``а (2).pdf``, ``а (3).pdf``…"""
    number, path = 2, target
    while path.exists():
        path = target.with_name(f"{target.stem} ({number}){target.suffix}")
        number += 1
    return path


def _move(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    os.replace(source, target)


@storage_lock()
def add_documents(slug: str, files: list[tuple[str, IO[bytes]]]) -> list[str]:
    """Добавить файлы в ``raw``; вернуть пути добавленных.

    Файл с тем же путём и содержимым пропускается. Если содержимое другое,
    остаются оба: новый получает номер, чтобы ничего не потерялось молча.
    Все файлы сначала пишутся рядом, поэтому сбой не оставляет половину.
    """
    paths = upload_paths([name for name, _ in files])
    if not any(paths):
        raise ValueError("Выберите файлы, которые нужно добавить")
    raw = _raw(slug)
    if not raw.is_dir():
        raise ValueError("Тендер не найден")

    added: list[str] = []
    with TemporaryDirectory(dir=raw.parent, prefix=".adding-") as folder:
        staged: list[tuple[Path, Path]] = []
        for number, (path, (_, stream)) in enumerate(zip(paths, files, strict=True)):
            if path is None:
                continue
            source = Path(folder) / str(number)
            save_file(source, stream)
            staged.append((source, raw / path))
        for source, target in staged:
            if target.is_file() and sha256_file(target) == sha256_file(source):
                continue
            target = _free(target)
            _move(source, target)
            added.append(target.relative_to(raw).as_posix())
    return added


def _expand_archive(slug: str, archive: Path) -> None:
    """Заменить архив в ``raw`` его содержимым, чтобы убрать из него один файл.

    Пути получаются те же, что в описи, поэтому заданные типы не теряются.
    Сам архив сохраняется отдельно.
    """
    raw = _raw(slug)
    with TemporaryDirectory(dir=raw.parent, prefix=".unpacking-") as folder:
        root = Path(folder)
        shutil.copy2(archive, root / archive.name)
        messages = unpack_all(root)
        warnings = {key for key, lines in messages.items()
                    if any(not line.startswith(EXTERNAL_SUCCESS) for line in lines)}
        # При совпадении имён «внутренняя папка» может быть чужим вложением.
        if archive.name in warnings or any(TARGET_CONFLICT in lines for lines in messages.values()):
            raise ValueError(
                f"Архив «{archive.name}» распакован не полностью. "
                "Уберите его целиком и добавьте файлы папкой"
            )
        (root / archive.name).unlink()
        for path in sorted(root.rglob("*")):
            inner = path.with_name(path.stem + UNPACKED_SUFFIX)
            if not path.is_file() or path.suffix.lower() not in ARCHIVE_EXTS or not inner.is_dir():
                continue
            # Не распакованный до конца вложенный архив опись попробует прочитать сама.
            if path.relative_to(root).as_posix() in warnings:
                shutil.rmtree(inner)
            else:
                path.unlink()
        unpacked = root / (archive.stem + UNPACKED_SUFFIX)
        target = archive.with_name(unpacked.name)
        if target.exists():
            raise ValueError(f"Папка «{target.name}» уже есть в тендере")
        os.replace(unpacked, target)
    kept = raw.parent / _ARCHIVES_NAME / archive.relative_to(raw)
    _move(archive, _free(kept))


def _archive_of(raw: Path, path: str) -> Path | None:
    """Архив в ``raw``, из которого распакован ``path``."""
    parts = PurePosixPath(path).parts
    for number, part in enumerate(parts[:-1]):
        if not part.endswith(UNPACKED_SUFFIX):
            continue
        folder = raw.joinpath(*parts[:number])
        stem = part.removesuffix(UNPACKED_SUFFIX)
        for found in sorted(folder.glob("*")) if folder.is_dir() else []:
            if found.is_file() and found.stem == stem and found.suffix.lower() in ARCHIVE_EXTS:
                return found
    return None


def _source_path(slug: str, path: str) -> str:
    """Загруженный файл записи описи: у преобразованного файла это исходник."""
    try:
        inv = load_inventory(work_dir(slug) / "inventory.json")
    except (OSError, ValueError):
        return path
    record = next((item for item in inv.documents if item.path == path), None)
    return record.converted_from or path if record is not None else path


def _load_removed_types(slug: str) -> dict[str, dict]:
    try:
        return json.loads(
            (tenders_dir() / slug / _REMOVED_TYPES_NAME).read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return {}


def _save_removed_types(slug: str, types: dict[str, dict]) -> None:
    path = tenders_dir() / slug / _REMOVED_TYPES_NAME
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(types, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


@storage_lock()
def remove_document(slug: str, path: str) -> str:
    """Убрать файл из тендера в ``removed``; вернуть путь убранного файла.

    Тип, заданный вручную, запоминается и вернётся вместе с файлом.
    """
    raw = _raw(slug)
    source = _source_path(slug, path)
    if source not in raw_files(slug):
        archive = _archive_of(raw, source)
        if archive is None:
            raise ValueError(f"Файл «{path}» не найден")
        _expand_archive(slug, archive)
        if source not in raw_files(slug):
            raise ValueError(f"Файл «{path}» не найден")

    target = _free(raw.parent / _REMOVED_NAME / source)
    _move(raw / source, target)

    overrides_path = work_dir(slug) / OVERRIDES_NAME
    overrides = load_overrides(overrides_path)
    override = overrides.pop(path, None)
    removed = target.relative_to(raw.parent / _REMOVED_NAME).as_posix()
    if override is not None:
        # Сохранить связь до проверки состава, которая уберёт запись из описи.
        inventory = work_dir(slug) / "inventory.json"
        if override.source_sha256 is None and inventory.is_file():
            try:
                inv = load_inventory(inventory)
            except (OSError, ValueError):
                override.source_sha256 = ""
            else:
                override.source_sha256 = source_hashes(inv.documents).get(path, "") if inv.tender == slug else ""
        types = _load_removed_types(slug)
        types[removed] = {
            "path": path,
            "source": source,
            "override": override.model_dump(mode="json"),
        }
        _save_removed_types(slug, types)
        save_overrides(overrides_path, overrides)
    return removed


@storage_lock()
def restore_document(slug: str, path: str) -> None:
    """Вернуть убранный файл на прежнее место вместе с типом, заданным вручную."""
    if path not in removed_files(slug):
        raise ValueError(f"Файл «{path}» не найден")
    raw = _raw(slug)
    types = _load_removed_types(slug)
    kept = types.pop(path, None)
    # Второй убранный файл с тем же путём лежит под номером, а вернуться должен под своим именем.
    target = _free(raw / (kept["source"] if kept else path))
    _move(raw.parent / _REMOVED_NAME / path, target)
    if kept is None:
        return

    # Имя занято другим файлом: опись увидит возвращённый файл под новым путём.
    place = target.relative_to(raw).as_posix()
    key = kept["path"]
    if place != kept["source"]:
        key = str(PurePosixPath(key).with_name(target.stem + PurePosixPath(key).suffix))
    overrides_path = work_dir(slug) / OVERRIDES_NAME
    overrides = load_overrides(overrides_path)
    overrides[key] = DocOverride.model_validate(kept["override"])
    save_overrides(overrides_path, overrides)
    _save_removed_types(slug, types)


@storage_lock()
def replace_book(slug: str, name: str, stream: IO[bytes]) -> None:
    """Добавить или заменить книгу «Расчет».

    Новая книга сначала читается: битая не затрагивает прежнюю. Прежние
    книги рядом с ``raw`` уходят в папку ``old-books``.
    """
    folder = tenders_dir() / slug
    base = PurePosixPath(name.replace("\\", "/")).name
    with TemporaryDirectory(dir=folder, prefix=".book-") as tmp:
        staged = Path(tmp) / base
        save_file(staged, stream)
        try:
            positions = load_gold(staged, slug)
        except Exception as error:  # noqa: BLE001 — книга пользователя любого происхождения
            raise ValueError(f"не удалось прочитать книгу «{base}»: {error}") from error
        stamp = f"{datetime.now():%Y%m%d-%H%M%S}"
        for old in sorted(folder.iterdir()):
            if old.is_file() and is_book(old):
                _move(old, _free(folder / _BOOKS_NAME / stamp / old.name))
        _move(staged, _free(folder / base))
    gold = gold_dir() / f"{slug}.json"
    if gold.is_file():
        kept = folder / _BOOKS_NAME / stamp / gold.name
        kept.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(gold, kept)
    save_positions(gold, positions)
