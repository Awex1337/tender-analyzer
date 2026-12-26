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

from pydantic import BaseModel, Field, PrivateAttr, field_validator

from tender.schema import JOB_CATEGORIES, Position, PositionList, RejectedPosition, SourceRef, load_positions

__all__ = [
    "DELETED_REASON",
    "AddedPosition",
    "RowEdit",
    "Edits",
    "position_key",
    "transfer_edits",
    "transfer_saved",
    "ResetEdits",
    "load_reset",
    "reset_edits",
    "restore_reset",
    "result_version",
    "load_edits",
    "save_edits",
    "set_row",
    "delete_rows",
    "take_apart",
    "insert_position",
    "row_order",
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
    #: Строку вынесли из состава изделия: в укрупнённом перечне она стоит отдельно.
    apart: bool = False


class AddedPosition(Position):
    """Строка, которой нет в собранном перечне: вписана вручную или возвращена из отброшенных.

    Attributes:
        after_row: Номер строки собранного перечня, после которой стоит эта;
            ``-1`` — перед первой, ``None`` — в самом конце. Несколько строк с
            одним местом идут по порядку в ``Edits.added``.
        deleted: Строку удалили; она остаётся в правках, чтобы её можно было вернуть.
        origin: Отброшенная позиция, если строку вернули из «Не вошло в перечень».
    """

    after_row: int | None = None
    deleted: bool = False
    origin: Position | None = None

    @classmethod
    def of(cls, position: Position, **extra: object) -> AddedPosition:
        """Добавленная строка из обычной позиции."""
        return cls.model_validate({**position.model_dump(), **extra})

    def plain(self) -> Position:
        """Обычная позиция без сведений о месте и удалении."""
        return Position.model_validate(self.model_dump(include=set(Position.model_fields)))


class Edits(BaseModel):
    """Все правки пользователя к одному собранному перечню."""

    base: str
    _revision: tuple[bytes | None] | None = PrivateAttr(default=None)
    rows: list[RowEdit] = Field(default_factory=list)
    added: list[AddedPosition] = Field(default_factory=list)

    @property
    def count(self) -> int:
        """Сколько строк исправлено, удалено, проверено и добавлено."""
        return len(self.rows) + len(self.added)

    @field_validator("added", mode="before")
    @classmethod
    def _wrap_positions(cls, value: object) -> object:
        """Обычные позиции становятся добавленными строками в конце перечня."""
        if not isinstance(value, list):
            return value
        return [
            AddedPosition.of(item) if type(item) is Position else item for item in value
        ]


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
    """Запись без изменения, галочки, удаления и выноса — её можно убрать."""
    return row.after is None and not row.checked and not row.deleted and not row.apart


def set_row(
    edits: Edits,
    index: int,
    before: Position,
    *,
    after: Position | None = None,
    checked: bool | None = None,
    deleted: bool | None = None,
    apart: bool | None = None,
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
    _update_row(result, index, before, after=after, checked=checked, deleted=deleted, apart=apart)
    return result


def _update_row(
    result: Edits,
    index: int,
    before: Position,
    *,
    after: Position | None = None,
    checked: bool | None = None,
    deleted: bool | None = None,
    apart: bool | None = None,
) -> None:
    """Изменить запись строки прямо в ``result``."""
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
    if apart is not None:
        row.apart = apart

    if row.after is not None and row.after == row.before:
        row.after = None
    if _is_empty(row):
        result.rows = [item for item in result.rows if item.index != index]
    result.rows.sort(key=lambda item: item.index)


def delete_rows(
    edits: Edits,
    positions: list[Position],
    indices: list[int],
    added: list[int],
    *,
    deleted: bool = True,
) -> Edits:
    """Удалить или вернуть несколько строк: собранных и добавленных.

    Args:
        edits: Правки; не меняются.
        positions: Собранный перечень.
        indices: Номера строк собранного перечня.
        added: Номера строк в ``edits.added``.
        deleted: ``False`` возвращает удалённые строки.
    """
    if any(not 0 <= number < len(positions) for number in indices) or any(
        not 0 <= number < len(edits.added) for number in added
    ):
        raise ValueError("Строк уже нет в перечне. Обновите страницу.")
    result = edits.model_copy(deep=True)
    for index in indices:
        _update_row(result, index, positions[index], deleted=deleted)
    for number in added:
        result.added[number].deleted = deleted
    return result


def take_apart(
    edits: Edits, positions: list[Position], indices: list[int], *, apart: bool = True
) -> Edits:
    """Вынести строки собранного перечня из состава изделия или вернуть обратно (``apart=False``)."""
    if any(not 0 <= number < len(positions) for number in indices):
        raise ValueError("Строк уже нет в перечне. Обновите страницу.")
    result = edits.model_copy(deep=True)
    for index in indices:
        _update_row(result, index, positions[index], apart=apart)
    return result


def insert_position(
    edits: Edits,
    position: Position,
    *,
    index: int | None = None,
    added_no: int | None = None,
    above: bool = False,
) -> tuple[Edits, int]:
    """Вставить строку рядом с выбранной; без выбранной — в конец перечня.

    Args:
        edits: Правки; не меняются.
        position: Новая строка.
        index: Выбрана строка собранного перечня с этим номером.
        added_no: Выбрана добавленная строка с этим номером.
        above: Вставить выше выбранной, а не ниже.

    Returns:
        Новые правки и номер вставленной строки в ``added``.
    """
    result = edits.model_copy(deep=True)
    number = len(result.added)
    after_row: int | None = None
    if added_no is not None:
        if not 0 <= added_no < len(result.added):
            raise ValueError("Строки уже нет в перечне. Обновите страницу.")
        after_row = result.added[added_no].after_row
        number = added_no if above else added_no + 1
    elif index is not None:
        after_row = index - 1 if above else index
        if not above:
            # Сразу под выбранной строкой, то есть раньше остальных с тем же местом.
            number = 0
    result.added.insert(number, AddedPosition.of(position, after_row=after_row))
    return result, number


def row_order(count: int, edits: Edits) -> list[tuple[int | None, int | None]]:
    """Порядок строк перечня: пары «номер в собранном, номер в ``added``».

    Удалённые строки остаются в списке: отбирает их вызывающий код.
    """
    places: dict[int | None, list[int]] = {}
    for number, item in enumerate(edits.added):
        place = item.after_row
        if place is not None and not -1 <= place < count:
            place = None
        places.setdefault(place, []).append(number)

    order: list[tuple[int | None, int | None]] = []
    order.extend((None, number) for number in places.get(-1, []))
    for index in range(count):
        order.append((index, None))
        order.extend((None, number) for number in places.get(index, []))
    order.extend((None, number) for number in places.get(None, []))
    return order


def applied(before: Position, row: RowEdit) -> Position:
    """Глубокая копия ``row.after`` или ``before`` с учётом галочки проверки.

    Количество не затрагивается: строка без количества остаётся спорной.
    """
    result = (row.after or before).model_copy(deep=True)
    # Состав берётся из свежей сборки: правка названия или количества его не меняет.
    result.branch = None if row.apart else before.branch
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
    for index, added_no in row_order(len(positions), edits):
        if index is None:
            added = edits.added[added_no]
            if added.deleted:
                rejected.append(RejectedPosition(position=added.plain(), reason=DELETED_REASON))
            else:
                kept.append(added.plain())
            continue
        position = positions[index]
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
    return kept, rejected


def position_key(p: Position) -> tuple:
    """Ключ позиции: имя, марка, количество, единица, первый источник и часть перечня.

    Источник описывается парой ``(file, sheet, page, table, row)``; если
    источников нет, все пять полей равны ``None``.
    Часть стоит последней: одна строка документа бывает и материалом, и работой.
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
        p.category.value if p.category in JOB_CATEGORIES else None,
    )


EDITABLE = ("name", "mark", "unit", "quantity", "note", "category")


def _moved_added(
    added: list[AddedPosition], old: list[Position], positions: list[Position]
) -> list[AddedPosition]:
    """Добавленные строки с местом в новой сборке.

    Место ищется по ближайшей строке прежнего перечня, которая есть и в новом:
    сначала выше, потом ниже. Если такой нет, строка встаёт в конец.
    """
    old_keys = [position_key(item) for item in old]
    counts = Counter(old_keys)
    new_keys = [position_key(item) for item in positions]
    counts_new = Counter(new_keys)
    unique = {key: i for i, key in enumerate(new_keys) if counts_new[key] == 1}

    def new_index(index: int) -> int | None:
        if not 0 <= index < len(old_keys) or counts[old_keys[index]] != 1:
            return None
        return unique.get(old_keys[index])

    def moved(place: int | None) -> int | None:
        if place is None:
            return None
        if place == -1:
            return -1
        for distance in range(len(old_keys)):
            above = new_index(place - distance)
            if above is not None:
                return above
            below = new_index(place + 1 + distance)
            if below is not None:
                return below - 1
        return None

    # Порядок строк с разными местами сохраняется, даже если место стало общим.
    ordered = sorted(
        added, key=lambda item: len(old) if item.after_row is None else item.after_row
    )
    return [
        item.model_copy(deep=True, update={"after_row": moved(item.after_row)})
        for item in ordered
    ]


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
    # Строка могла перейти в другую часть перечня: тогда её ищут без части.
    parts_old = Counter(key[:-1] for key in map(position_key, old))
    parts_new: dict[tuple, list[tuple]] = {}
    for item in indices:
        parts_new.setdefault(item[:-1], []).append(item)
    result = Edits(base=base, added=_moved_added(edits.added, previous or [], positions))
    lost = []
    for row in edits.rows:
        before = row.before
        key = position_key(before)
        place = key
        if key not in indices and parts_old[key[:-1]] == 1 and len(parts_new.get(key[:-1], ())) == 1:
            place = parts_new[key[:-1]][0]
        if (counts[key] != 1 or edited[key] != 1 or counts_new[place] != 1
                or (previous is not None and not (
                    0 <= row.index < len(old) and old[row.index] == before))):
            lost.append(row.model_copy(deep=True))
            continue
        index = indices[place]
        fresh = positions[index]
        # Во что входит строка, на её правку не влияет.
        changed = fresh.model_copy(update={"branch": None}) != before.model_copy(update={"branch": None})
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
                          checked=row.checked and not changed, deleted=row.deleted, apart=row.apart)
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


_RESET_NAME = "edits_reset.json"
_LOST_NAME = "edits_lost.json"


class ResetEdits(BaseModel):
    """Отменённые все сразу правки: лежат рядом, чтобы их можно было вернуть.

    Attributes:
        edits: Правки, какими они были.
        lost: Журнал переноса ``edits_lost.json``, который к ним относился.
    """

    edits: Edits
    lost: list[dict] = Field(default_factory=list)

    @property
    def count(self) -> int:
        """Сколько строк было исправлено."""
        return self.edits.count


def load_reset(wd: str | Path) -> ResetEdits | None:
    """Отменённые правки, которые можно вернуть; ``None``, если их нет."""
    path = Path(wd) / _RESET_NAME
    return ResetEdits.model_validate_json(path.read_bytes()) if path.exists() else None


def _put_aside(work: Path, reset: ResetEdits | None) -> None:
    """Отложить нынешние правки, а на их место поставить ``reset``.

    Прежние версии всех файлов вместе с отложенными раньше правками остаются в ``.a8``.
    """
    names = ("result.json", "edits.json", _LOST_NAME, _RESET_NAME)
    old = {name: (work / name).read_bytes() if (work / name).exists() else None for name in names}
    current = Edits.model_validate_json(old["edits.json"]) if old["edits.json"] else None
    texts: dict[str, str | None] = {"edits.json": None, _LOST_NAME: None, _RESET_NAME: None}
    if current is not None and current.count:
        lost = json.loads(old[_LOST_NAME]) if old[_LOST_NAME] else []
        texts[_RESET_NAME] = ResetEdits(edits=current, lost=lost).model_dump_json(indent=2)
    if reset is not None:
        texts["edits.json"] = reset.edits.model_dump_json(indent=2) + "\n"
        if reset.lost:
            texts[_LOST_NAME] = json.dumps(reset.lost, ensure_ascii=False, indent=2)
    with TemporaryDirectory(dir=work) as tmp:
        changes: dict[str, Path | None] = {}
        for name, text in texts.items():
            changes[name] = None
            if text is not None:
                changes[name] = Path(tmp) / name
                changes[name].write_text(text, encoding="utf-8")
        publish(work, changes, expected=old)


def reset_edits(wd: str | Path) -> int:
    """Отменить все правки сразу, в том числе к прежней сборке; возвращает их число.

    Правки не стираются: их вернёт ``restore_reset``.
    """
    work = Path(wd)
    check_ready(work)
    path = work / "edits.json"
    current = load_edits(path)
    if current is None or not current.count:
        raise ValueError("Ручных правок нет.")
    _put_aside(work, None)
    return current.count


def restore_reset(wd: str | Path) -> int:
    """Вернуть отменённые правки; сделанные после отмены откладываются вместо них."""
    work = Path(wd)
    check_ready(work)
    reset = load_reset(work)
    if reset is None:
        raise ValueError("Отменённых правок нет.")
    _put_aside(work, reset)
    return reset.count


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
