"""Из каких документов собран перечень и не изменились ли они с тех пор."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from tender.config import work_dir
from tender.ingest.inventory import Inventory, load_inventory

__all__ = ["is_outdated", "remember_used", "save_used"]

# Список документов, из которых собран перечень, сам перечень и опись.
_USED_NAME = "used_documents.json"
_RESULT_NAME = "result.json"
_INVENTORY_NAME = "inventory.json"


def _used(inv: Inventory) -> dict[str, list[object]]:
    """Учитываемые документы: содержимое, тип и отдельно выбранные страницы."""
    return {
        record.path: [record.sha256, record.doc_type.value, record.spec_pages]
        for record in inv.documents
        if record.relevant
    }


def _version(work: Path) -> str | None:
    """Отпечаток собранного перечня; ``None`` — перечня нет."""
    try:
        return hashlib.sha256((work / _RESULT_NAME).read_bytes()).hexdigest()
    except FileNotFoundError:
        return None


def _saved(work: Path) -> dict | None:
    """Запомненный список документов либо ``None``, если его нет или он испорчен."""
    try:
        data = json.loads((work / _USED_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def save_used(slug: str) -> None:
    """Запомнить, что перечень собран из документов нынешней описи."""
    work = work_dir(slug)
    version = _version(work)
    if version is None or not (work / _INVENTORY_NAME).is_file():
        return
    used = _used(load_inventory(work / _INVENTORY_NAME))
    target = work / _USED_NAME
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(
        json.dumps({"result": version, "documents": used}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    os.replace(tmp, target)


def remember_used(slug: str) -> None:
    """Запомнить документы перед их изменением, если для этого перечня они не записаны.

    Нужно для перечней, собранных до появления этой записи или из консоли.
    """
    work = work_dir(slug)
    version = _version(work)
    if version is None:
        return
    saved = _saved(work)
    if saved is None or saved.get("result") != version:
        save_used(slug)


def is_outdated(slug: str) -> bool:
    """Изменились ли документы или их типы после сборки перечня."""
    work = work_dir(slug)
    saved = _saved(work)
    if saved is None or saved.get("result") != _version(work):
        return False
    try:
        inv = load_inventory(work / _INVENTORY_NAME)
    except (OSError, ValueError):
        return False
    return saved.get("documents") != _used(inv)
