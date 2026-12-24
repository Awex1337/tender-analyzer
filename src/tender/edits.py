"""Правки пользователя к собранному перечню позиций.

Собранный ``result.json`` никогда не изменяется: все ручные исправления
живут рядом, в ``<work>/edits.json``, и накладываются на него при выгрузке.
"""

from __future__ import annotations

import hashlib
import json
import os
from tempfile import TemporaryDirectory
from collections import Counter
from uuid import uuid4
from tender.safe_store import check_ready, publish
from pathlib import Path

from pydantic import BaseModel, Field, PrivateAttr

from tender.schema import Position, PositionList, RejectedPosition, SourceRef, load_positions

__all__ = [
    "DELETED_REASON",
    "RowEdit",
    "Edits",
    "position_key",
    "transfer_edits",
    "transfer_saved",
    "result_version",
    "load_edits",
    "save_edits",
    "set_row",
    "applied",
    "final_positions",
    "open_edits",
]

# Причина отклонения для строк, удалённых пользователем.
DELETED_REASON = "удалено пользователем"


class RowEdit(BaseModel):
    """Правка одной строки собранного перечня."""

    index: int
    before: Position
    after: Position | None = None
    checked: bool = False
    deleted: bool = False


class Edits(BaseModel):
    """Все правки пользователя к одному собранному перечню."""

    base: str
    _revision: tuple[bytes | None] | None = PrivateAttr(default=None)
    rows: list[RowEdit] = Field(default_factory=list)
    added: list[Position] = Field(default_factory=list)


def result_version(path: str | Path) -> str:
    """SHA-256 (шестнадцатеричный) от байтов файла ``result.json``."""
    data = Path(path).read_bytes()
    return hashlib.sha256(data).hexdigest()


def load_edits(path: str | Path) -> Edits | None:
    """Прочитать правки; ``None``, если файла нет."""
    target = Path(path)
    if not target.exists():
        return None
    return Edits.model_validate_json(target.read_text(encoding="utf-8"))


def save_edits(path: str | Path, edits: Edits) -> None:
    """Записать правки в UTF-8 через временный файл и ``os.replace``."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    work = target.parent
    check_ready(work)
    with TemporaryDirectory(dir=work) as tmp:
        stage = Path(tmp) / target.name
        stage.write_text(edits.model_dump_json(indent=2) + "\n", encoding="utf-8")
        if target.name != "edits.json":
            os.replace(stage, target)
            return
        current = work / "result.json"
        data = current.read_bytes() if current.exists() else None
        if len(edits.base) == 64 and (data is None or hashlib.sha256(data).hexdigest() != edits.base):
            raise ValueError("Сборка изменилась. Обновите перечень.")
        expected = {"result.json": data}
        if edits._revision is not None:
            expected[target.name] = edits._revision[0]
        publish(work, {target.name: stage}, expected=expected)


def _is_empty(row: RowEdit) -> bool:
    """Запись без изменения, галочки и удаления — её можно убрать."""
    return row.after is None and not row.checked and not row.deleted


def set_row(
    edits: Edits,
    index: int,
    before: Position,
    *,
    after: Position | None = None,
    checked: bool | None = None,
    deleted: bool | None = None,
) -> Edits:
    """Вернуть глубокую копию правок с одной записью по ``index``.

    ``None`` означает «не менять это свойство». ``after``, равный ``before``,
    сбрасывает изменение. Запись без изменения, галочки и удаления удаляется.
    """
    if "drawing_hold" in before.flags and (checked or (
        after is not None and (after.quantity is not None or after.unit != before.unit)
    )):
        raise ValueError("Сначала согласуйте расхождение количества с книгой.")
    result = edits.model_copy(deep=True)
    row = next((item for item in result.rows if item.index == index), None)
    if row is None:
        row = RowEdit(index=index, before=before.model_copy(deep=True))
        result.rows.append(row)

    if after is not None:
        row.after = after.model_copy(deep=True)
    if checked is not None:
        row.checked = checked
    if deleted is not None:
        row.deleted = deleted

    if row.after is not None and row.after == row.before:
        row.after = None
    if _is_empty(row):
        result.rows = [item for item in result.rows if item.index != index]
    result.rows.sort(key=lambda item: item.index)
    return result


def applied(before: Position, row: RowEdit) -> Position:
    """Глубокая копия ``row.after`` или ``before`` с учётом галочки проверки.

    Количество не затрагивается: строка без количества остаётся спорной.
    """
    result = (row.after or before).model_copy(deep=True)
    if "drawing_hold" in before.flags:
        # Правка названия или примечания не является решением по количеству.
        result.quantity = None
        result.unit = before.unit
        result.qty_conflict = True
        result.flags = list(before.flags)
        result.sources = before.model_copy(deep=True).sources
        result.quantity_by_source = dict(before.quantity_by_source)
        if before.note and before.note not in (result.note or ""):
            result.note = " ".join(filter(None, [result.note, before.note]))
    elif row.checked:
        result.qty_conflict = False
        result.flags = []
        result.confidence = 1.0
    return result


def final_positions(
    positions: list[Position], edits: Edits
) -> tuple[list[Position], list[RejectedPosition]]:
    """Итоговый список позиций и отклонённые строки; аргументы не меняются."""
    by_index: dict[int, RowEdit] = {row.index: row for row in edits.rows}
    kept: list[Position] = []
    rejected: list[RejectedPosition] = []
    for index, position in enumerate(positions):
        row = by_index.get(index)
        if row is None:
            kept.append(position.model_copy(deep=True))
            continue
        if row.deleted:
            rejected.append(
                RejectedPosition(
                    position=position.model_copy(deep=True), reason=DELETED_REASON
                )
            )
            continue
        kept.append(applied(position, row))
    kept.extend(position.model_copy(deep=True) for position in edits.added)
    return kept, rejected


def position_key(p: Position) -> tuple:
    """Ключ позиции: имя, марка, количество, единица и первый источник.

    Источник описывается парой ``(file, sheet, page, table, row)``; если
    источников нет, все пять полей равны ``None``.
    """
    src: SourceRef | None = p.sources[0] if p.sources else None
    quantity = p.quantity
    if "drawing_hold" in p.flags:
        # Только для ключа переноса. В результате и в выгрузке количество пустое.
        for ref in p.sources:
            if (ref.snippet or "").startswith("PDFium · ") and ref.file in p.quantity_by_source:
                quantity = float(p.quantity_by_source[ref.file].split()[0])
                break
    return (
        p.name,
        p.mark,
        quantity,
        p.unit,
        src.file if src else None,
        src.sheet if src else None,
        src.page if src else None,
        src.table if src else None,
        src.row if src else None,
    )


EDITABLE = ("name", "mark", "unit", "quantity", "note", "category")


def transfer_edits(
    edits: Edits, positions: list[Position], base: str, *,
    previous: list[Position] | None = None,
) -> tuple[Edits, list[RowEdit]]:
    """Перенести дельту формы. Для сохранённых правок previous — полный старый список."""
    old = previous if previous is not None else [row.before for row in edits.rows]
    counts = Counter(map(position_key, old))
    edited = Counter(position_key(row.before) for row in edits.rows)
    counts_new = Counter(map(position_key, positions))
    indices = {position_key(p): i for i, p in enumerate(positions)}
    result = Edits(base=base, added=[p.model_copy(deep=True) for p in edits.added])
    lost = []
    for row in edits.rows:
        before = row.before
        key = position_key(before)
        if (counts[key] != 1 or edited[key] != 1 or counts_new[key] != 1
                or (previous is not None and not (
                    0 <= row.index < len(old) and old[row.index] == before))):
            lost.append(row.model_copy(deep=True))
            continue
        index = indices[key]
        fresh = positions[index]
        changed = fresh != before
        delta = {}
        if row.after is not None:
            delta = {k: getattr(row.after, k) for k in EDITABLE
                     if getattr(before, k) != getattr(row.after, k)}
        # Предупреждение добавляется отдельно в applied и не затирает заметку.
        conflict = any(getattr(fresh, k) not in (getattr(before, k), v)
                       for k, v in delta.items()
                       if not (k == "note" and "drawing_hold" in fresh.flags))
        if "drawing_hold" in fresh.flags and ("quantity" in delta or "unit" in delta):
            # Старая правка хранится в журнале и в резервной копии А8.
            conflict = True
        if conflict or (changed and row.deleted):
            lost.append(row.model_copy(deep=True))
            continue
        if changed:
            # Даже если дельта применима, новую доказательную базу надо проверить.
            lost.append(row.model_copy(deep=True))
        new_row = RowEdit(index=index, before=fresh.model_copy(deep=True),
                          after=fresh.model_copy(deep=True, update=delta) if delta else None,
                          checked=row.checked and not changed, deleted=row.deleted)
        if not _is_empty(new_row):
            result.rows.append(new_row)
    result.rows.sort(key=lambda r: r.index)
    return result, lost


def _previous(work: Path, version: str) -> list[Position]:
    for path in (work / ".a8").glob("*/result.json"):
        if result_version(path) == version:
            return load_positions(path).positions
    # Без старой версии нельзя исключить наличие второго такого же ключа.
    return []


def transfer_saved(wd: str | Path) -> list[RowEdit]:
    """Сохранить исходные правки и журнал строк для ручной проверки."""
    work = Path(wd)
    check_ready(work, for_export=True)
    target = work / "edits.json"
    if not target.exists():
        return []
    original = target.read_bytes()
    edits = Edits.model_validate_json(original)
    data = (work / "result.json").read_bytes()
    base = hashlib.sha256(data).hexdigest()
    if edits.base == base:
        return []
    positions = PositionList.model_validate_json(data).positions
    transferred, lost = transfer_edits(edits, positions, base, previous=_previous(work, edits.base))
    prefix = "".join(c if c.isalnum() or c == "-" else "_" for c in edits.base[:8])
    backup = work / f"edits.{prefix}.json"
    if backup.exists():
        backup = work / f"edits.{prefix}.{uuid4().hex}.json"
    with backup.open("xb") as stream:
        stream.write(original)
    with TemporaryDirectory(dir=work) as tmp:
        new = Path(tmp) / "edits.json"
        new.write_text(transferred.model_dump_json(indent=2) + "\n", encoding="utf-8")
        changes = {new.name: new}
        if lost:
            log = work / "edits_lost.json"
            history = json.loads(log.read_bytes()) if log.exists() else []
            for row in lost:
                item = row.model_dump(mode="json")
                candidates = [i for i, pos in enumerate(positions)
                              if position_key(pos) == position_key(row.before)]
                applied_indices = {r.index for r in transferred.rows}
                item["status"] = (
                    "Правка наложена, проверьте новые данные"
                    if len(candidates) == 1 and candidates[0] in applied_indices
                    else "Автоматически не перенесено"
                )
                item["candidates"] = [i + 1 for i in candidates]
                item["base"] = edits.base
                item["backup"] = backup.name
                history.append(item)
            staged = Path(tmp) / log.name
            staged.write_text(json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")
            changes[log.name] = staged
        publish(work, changes, expected={"result.json": data, "edits.json": original})
    return lost


def open_edits(wd: str | Path) -> tuple[list[Position], Edits, bool]:
    """Позиции, правки и признак устаревания для каталога работы ``wd``."""
    work = Path(wd)
    check_ready(work)
    result_path = work / "result.json"
    edits_path = work / "edits.json"
    data = result_path.read_bytes()
    positions = PositionList.model_validate_json(data).positions
    version = hashlib.sha256(data).hexdigest()
    raw = edits_path.read_bytes() if edits_path.exists() else None
    saved = Edits.model_validate_json(raw) if raw is not None else Edits(base=version)
    saved._revision = (raw,)
    return positions, saved, saved.base != version
