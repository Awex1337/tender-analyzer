"""Правки пользователя к собранному перечню позиций.

Собранный ``result.json`` никогда не изменяется: все ручные исправления
живут рядом, в ``<work>/edits.json``, и накладываются на него при выгрузке.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from pydantic import BaseModel, Field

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
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(edits.model_dump_json(indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, target)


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
    if row.checked:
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
    return (
        p.name,
        p.mark,
        p.quantity,
        p.unit,
        src.file if src else None,
        src.sheet if src else None,
        src.page if src else None,
        src.table if src else None,
        src.row if src else None,
    )


def transfer_edits(
    edits: Edits, positions: list[Position], base: str
) -> tuple[Edits, list[RowEdit]]:
    """Перенести правки на заново собранный список позиций.

    Правка переносится только если её ключ встречается ровно один раз и в
    новых позициях, и среди правок: копия получает новый ``index`` и ``before``
    из новой позиции. Остальные строки возвращаются вторым списком в исходном
    порядке. ``added`` сохраняется всегда. Аргументы не изменяются.
    """
    new_counts: dict[tuple, int] = {}
    for position in positions:
        key = position_key(position)
        new_counts[key] = new_counts.get(key, 0) + 1

    old_counts: dict[tuple, int] = {}
    for row in edits.rows:
        key = position_key(row.before)
        old_counts[key] = old_counts.get(key, 0) + 1

    rows: list[RowEdit] = []
    lost: list[RowEdit] = []
    for row in edits.rows:
        key = position_key(row.before)
        if new_counts.get(key, 0) == 1 and old_counts.get(key, 0) == 1:
            index = next(
                i for i, position in enumerate(positions) if position_key(position) == key
            )
            rows.append(
                RowEdit(
                    index=index,
                    before=positions[index].model_copy(deep=True),
                    after=row.after.model_copy(deep=True) if row.after else None,
                    checked=row.checked,
                    deleted=row.deleted,
                )
            )
        else:
            lost.append(row.model_copy(deep=True))

    rows.sort(key=lambda item: item.index)
    result = Edits(base=base, rows=rows, added=[p.model_copy(deep=True) for p in edits.added])
    return result, lost


def transfer_saved(wd: str | Path) -> list[RowEdit]:
    """Перенести сохранённые правки каталога ``wd`` на текущий ``result.json``.

    Если правки не устарели, возвращается пустой список. Иначе старая копия
    сохраняется в ``edits.<8 символов base>.json``, ``edits.json`` перезаписывается
    перенесёнными правками, а перенесённые не удаётся — в ``edits_lost.json``.
    """
    work = Path(wd)
    positions, edits, stale = open_edits(work)
    if not stale:
        return []

    old_copy = work / f"edits.{edits.base[:8]}.json"
    old_copy.write_text(
        edits.model_dump_json(indent=2) + "\n", encoding="utf-8"
    )

    base = result_version(work / "result.json")
    transferred, lost = transfer_edits(edits, positions, base)
    save_edits(work / "edits.json", transferred)

    lost_path = work / "edits_lost.json"
    if lost:
        lost_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = lost_path.with_name(lost_path.name + ".tmp")
        tmp.write_text(
            json.dumps(
                [row.model_dump(mode="json") for row in lost], ensure_ascii=False, indent=2
            )
            + "\n",
            encoding="utf-8",
        )
        os.replace(tmp, lost_path)
    elif lost_path.exists():
        lost_path.unlink()
    return lost


def open_edits(wd: str | Path) -> tuple[list[Position], Edits, bool]:
    """Позиции, правки и признак устаревания для каталога работы ``wd``."""
    work = Path(wd)
    result_path = work / "result.json"
    edits_path = work / "edits.json"
    positions: list[Position] = load_positions(result_path).positions
    version = result_version(result_path)
    saved = load_edits(edits_path)
    if saved is None:
        return positions, Edits(base=version), False
    return positions, saved, saved.base != version
