"""Ручные правки описи пакета тендера.

Правки лежат в файле ``<work>/inventory.overrides.json`` — словаре
``{путь: {doc_type, relevant, section, checked}}``. Модуль только читает и пишет этот файл и
применяет правки к копии описи: исходный объект :class:`Inventory` не меняется.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from pydantic import BaseModel

from tender.ingest.classify import is_relevant
from tender.ingest.inventory import DocType, DocumentRecord, Inventory, load_inventory

__all__ = ["DocOverride", "apply_overrides", "chosen_paths", "load_overrides", "reads_whole", "save_overrides", "whole_type"]

# Имя файла ручных правок внутри рабочей папки.
OVERRIDES_NAME = "inventory.overrides.json"


class DocOverride(BaseModel):
    """Ручная правка одной записи описи.

    Attributes:
        doc_type: Тип документа; ``None`` — тип не правится.
        relevant: Признак участия в сверке; ``None`` — не правится.
        section: Раздел проектной документации, если человек выбрал раздел.
        checked: Человек посмотрел файл и оставил как есть.
    """

    doc_type: DocType | None = None
    relevant: bool | None = None
    section: str | None = None
    checked: bool = False
    # None — прежний формат, пустая строка — исходный файл установить не удалось.
    source_sha256: str | None = None


def source_hashes(records: list[DocumentRecord]) -> dict[str, str]:
    """У конвертированных документов сравниваем исходник, а не результат LibreOffice."""
    hashes = {r.path: r.sha256 for r in records}
    return {r.path: hashes.get(r.converted_from or r.path, "") for r in records}


def matching_overrides(
    work: Path, records: list[DocumentRecord], slug: str
) -> tuple[dict[str, DocOverride], list[str]]:
    """Отделить старый выбор до поиска копий. Не забывать привязку при исчезновении файла."""
    path = work / OVERRIDES_NAME
    saved = load_overrides(path)
    previous = work / "inventory.json"
    current = source_hashes(records)
    old = {}
    if saved and previous.is_file():
        inv = load_inventory(previous)
        if inv.tender == slug:
            old = source_hashes(inv.documents)
    elif saved and not (work / "files").exists() and not (work / "result.json").exists():
        # До первой сборки возможен явный выбор. Старый JSON без привязки
        # и без прежней описи не подтверждает тождество документов.
        old = {
            name: current[name] for name, choice in saved.items()
            if name in current and "source_sha256" in choice.model_fields_set
        }

    matched = {}
    warnings = []
    changed = False
    for name, choice in saved.items():
        expected = choice.source_sha256
        if expected is None:
            expected = old.get(name, "")
        if expected and expected == current.get(name):
            matched[name] = choice
            continue
        if choice.source_sha256 is None:
            choice.source_sha256 = expected
            changed = True
        reason = "файла нет" if name not in current else (
            "содержимое изменилось" if expected else "не удалось подтвердить исходный файл"
        )
        warnings.append(f"правка описи не применена, {reason}: {name}")
    if changed:
        save_overrides(path, saved)
    return matched, warnings


def whole_type(path: str) -> DocType:
    """Тип, с которым файл читается целиком: книга Excel — ведомость, остальное — спецификация."""
    return DocType.VOR if path.lower().endswith((".xlsx", ".xlsm")) else DocType.SPEC_DRAWING


def reads_whole(record: DocumentRecord) -> bool:
    """Читать ли файл целиком по отметке «Учитывать»: сама программа взяла бы из раздела не всё."""
    return record.doc_type is DocType.PROJECT_SECTION


def load_overrides(path: Path) -> dict[str, DocOverride]:
    """Прочитать правки из ``path``; отсутствующий файл даёт пустой словарь.

    Args:
        path: Путь к ``inventory.overrides.json``.

    Returns:
        Словарь «путь -> правка».
    """
    target = Path(path)
    if not target.is_file():
        return {}
    raw = json.loads(target.read_text(encoding="utf-8"))
    return {key: DocOverride.model_validate(value) for key, value in raw.items()}


def save_overrides(path: Path, overrides: dict[str, DocOverride]) -> None:
    """Записать ``overrides`` в ``path`` атомарно: через ``.tmp`` и ``os.replace``.

    Args:
        path: Путь к ``inventory.overrides.json``.
        overrides: Правки по путям файлов.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {key: value.model_dump(mode="json") for key, value in overrides.items()}
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    os.replace(tmp, target)


def chosen_paths(overrides: dict[str, DocOverride]) -> set[str]:
    """Пути файлов, которые человек велел читать: отметкой «Учитывать» или типом.

    Args:
        overrides: Правки по posix-путям файлов.

    Returns:
        Пути, у которых правка включает файл в сверку.
    """
    return {
        path
        for path, override in overrides.items()
        if override.relevant
        or (
            override.relevant is None
            and override.doc_type is not None
            and is_relevant(override.doc_type)
        )
    }


def apply_overrides(inv: Inventory, overrides: dict[str, DocOverride]) -> Inventory:
    """Вернуть копию ``inv`` с применёнными правками; аргумент не изменяется.

    Правка применяется, только если запись найдена и она пригодна для сверки:
    нет результата конвертации (``converted_to is None``) и статус ``ok``.

    Args:
        inv: Опись пакета тендера.
        overrides: Правки по posix-путям файлов.

    Returns:
        Копия описи с применёнными правками и предупреждениями о неприменённых.
    """
    result = inv.model_copy(deep=True)
    by_path = {record.path: record for record in result.documents}

    for path, override in overrides.items():
        record = by_path.get(path)
        if record is None:
            result.warnings.append(f"правка описи не применена, файла нет: {path}")
            continue

        usable = record.converted_to is None and record.status == "ok"

        if override.doc_type is not None:
            # Тип задан человеком: документ читается целиком, а не по найденным страницам.
            record.spec_pages = []
            record.other_table_pages = []
            # В смете ищутся только работы, даже если смету указал человек.
            record.jobs_only = override.doc_type is DocType.ESTIMATE
            record.section = override.section
            record.doc_type = override.doc_type
            record.doc_type_reason = "исправлено вручную"
            record.relevant = (is_relevant(record.doc_type) or record.jobs_only) and (
                record.duplicate_of is None and usable
            )

        record.checked = (
            override.checked or override.doc_type is not None or override.relevant is not None
        )

        if override.relevant is not None:
            if override.relevant and reads_whole(record):
                record.doc_type = whole_type(record.path)
                record.jobs_only = False
                record.other_table_pages = []
            record.relevant = override.relevant and usable

    return result
