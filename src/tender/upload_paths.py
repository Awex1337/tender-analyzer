"""Пути загруженных файлов внутри папки ``raw`` тендера.

Браузер присылает выбранную папку списком имён вида «Тендер/Том 1/а.pdf»,
вместе со скрытыми и служебными файлами. Модуль превращает такой список в
безопасные неповторяющиеся пути; на диск он не обращается.
"""

from __future__ import annotations

import re

from tender.ingest.names import is_service_path, shorten_name

__all__ = ["upload_paths"]

# Имя с буквой диска: «C:\\папка\\а.pdf».
_DRIVE_RE = re.compile(r"[A-Za-z]:")


def _parts(name: str) -> list[str]:
    """Части пути; у абсолютного пути и пути с ``..`` остаётся только имя файла."""
    text = name.replace("\\", "/")
    parts = [part for part in text.split("/") if part not in ("", ".")]
    if text.startswith("/") or _DRIVE_RE.match(text) or ".." in parts:
        return [part for part in parts if part != ".."][-1:]
    return parts


def _drop_common_folders(paths: list[list[str]]) -> None:
    """Убрать на месте верхние папки, общие для всех файлов."""
    while paths and all(len(parts) > 1 for parts in paths):
        if len({parts[0] for parts in paths}) > 1:
            return
        for parts in paths:
            del parts[0]


def _numbered(name: str, number: int) -> str:
    """Имя с номером перед расширением: ``а (2).pdf``."""
    stem, dot, suffix = name.rpartition(".")
    if not dot or not stem:
        return f"{name} ({number})"
    return f"{stem} ({number}).{suffix}"


def upload_paths(names: list[str]) -> list[str | None]:
    """Пути файлов внутри ``raw`` в том же порядке, что и ``names``.

    Служебные файлы пропускаются. Папка, общая для всех файлов, убирается, чтобы
    «Тендер/raw/…» не превратилось в ``raw/raw/…``. Совпавшие пути получают номер.

    Args:
        names: Имена файлов, как их прислал браузер.

    Returns:
        Относительные пути через ``/``; ``None`` — файл пропущен.
    """
    split: list[list[str] | None] = []
    for name in names:
        parts = _parts(name)
        split.append(None if not parts or is_service_path("/".join(parts)) else parts)
    _drop_common_folders([parts for parts in split if parts is not None])

    used: set[str] = set()
    result: list[str | None] = []
    for parts in split:
        if parts is None:
            result.append(None)
            continue
        *folders, last = (shorten_name(part) for part in parts)
        path = "/".join([*folders, last])
        number = 2
        while path in used:
            path = "/".join([*folders, _numbered(last, number)])
            number += 1
        used.add(path)
        result.append(path)
    return result
