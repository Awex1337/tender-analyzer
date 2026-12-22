"""Сборка перечня в предметы: ранги источников и привязка чертежей к строкам ВОР."""

from __future__ import annotations

import re
from dataclasses import dataclass

from tender.assemble.compare import numbers, quantities_agree, sum_key
from tender.normalize import norm_text
from tender.schema import Position

__all__ = ["Item", "source_rank", "link_by_code", "sum_within"]

# Ранги источников: чертёж, таблица PDF, строка ВОР, опросный лист, текст.
_RANK_BY_KIND: dict[str, int] = {"docx": 1, "pdf": 2, "vor": 3, "quest": 4, "text": 5}

# Надбавка за скан с распознаванием.
_OCR_PENALTY = 10

# Слова имени минимум такой длины участвуют в префиксах.
_MIN_WORD_LEN = 4

# Длина префикса слова.
_PREFIX_LEN = 3

# Точность округления суммарного количества.
_QTY_PRECISION = 6


@dataclass
class Item:
    """Предмет перечня: позиции-источники и строки, к которым они привязаны."""

    members: list[Position]
    rows: list[list[Position]]


def _kind(p: Position) -> str:
    """Вид источника позиции по её первой ссылке."""
    if not p.sources:
        return "text"
    src = p.sources[0]
    if src.sheet is not None:
        return "vor"
    if src.file.lower().endswith(".docx"):
        return "docx" if src.table is not None else "text"
    if src.table is not None:
        return "pdf"
    return "quest"


def source_rank(p: Position) -> int:
    """Ранг источника позиции: меньше — надёжнее; скан с OCR получает +10."""
    rank = _RANK_BY_KIND[_kind(p)]
    if p.sources and p.sources[0].ocr is True:
        rank += _OCR_PENALTY
    return rank


def _digits(p: Position) -> set[str]:
    """Целые числа из имени позиции без разделителей."""
    sizes, rest = numbers(norm_text(p.name))
    return {re.sub(r"\D", "", x) for x in sizes | set(rest)}


def _prefixes(p: Position) -> set[str]:
    """Трёхсимвольные префиксы длинных слов имени позиции."""
    return {
        word[:_PREFIX_LEN]
        for word in re.findall(rf"[а-яa-z]{{{_MIN_WORD_LEN},}}", norm_text(p.name))
    }


def _vor_rows(positions: list[Position]) -> list[tuple[int, Position]]:
    """Индексы строк ВОР в порядке следования в перечне."""
    return [(index, p) for index, p in enumerate(positions) if _kind(p) == "vor"]


def _code(p: Position) -> str | None:
    """Нормализованный шифр чертежа или ``None``, если его нет."""
    if not p.sources:
        return None
    sheet_code = p.sources[0].sheet_code
    if not sheet_code:
        return None
    return norm_text(sheet_code)


def _matches(p: Position, row: Position, code: str) -> bool:
    """Подходит ли строка ВОР чертежу ``p`` по шифру, количеству, словам и числам."""
    if code not in norm_text(f"{row.section or ''} {row.note or ''}"):
        return False
    if not quantities_agree(p, row):
        return False
    if not _prefixes(p) & _prefixes(row):
        return False
    return _digits(p) <= _digits(row)


def _matches_quest(p: Position, row: Position, code: str) -> bool:
    """Подходит ли строка ВОР опросному листу ``p``: шифр есть в примечании."""
    return code in norm_text(row.note or "")


def link_by_code(positions: list[Position]) -> dict[int, int]:
    """Привязка индексов чертежей и опросных листов к индексам строк ВОР.

    Для каждой позиции-чертежа или опросного листа с шифром берётся первая
    подходящая строка ВОР, которой ещё не назначена привязка.
    """
    rows = _vor_rows(positions)
    links: dict[int, int] = {}
    used: set[int] = set()

    for index, p in enumerate(positions):
        kind = _kind(p)
        if kind == "vor":
            continue
        code = _code(p)
        if code is None:
            continue
        for row_index, row in rows:
            if row_index in used:
                continue
            suitable = _matches_quest(p, row, code) if kind == "quest" else _matches(p, row, code)
            if suitable:
                links[index] = row_index
                used.add(row_index)
                break
    return links


def _area(p: Position) -> tuple:
    """Область суммирования позиции.

    Позиции без ссылок не суммируются, строки ВОР различаются по листу, таблицы
    DOCX — по номеру таблицы, а весь PDF-документ образует одну область.
    """
    if not p.sources:
        return ("none", id(p))
    src = p.sources[0]
    kind = _kind(p)
    if kind == "vor":
        return (src.file, src.sheet)
    if kind in ("docx", "text"):
        return (src.file, src.table)
    return (src.file,)


def _total(members: list[Position]) -> float | None:
    """Сумма известных количеств, округлённая до шести знаков, или ``None``."""
    known = [p.quantity for p in members if p.quantity is not None]
    if not known:
        return None
    return round(sum(known), _QTY_PRECISION)


def _sheet(p: Position) -> str | None:
    """Лист ВОР позиции или ``None``."""
    if not p.sources:
        return None
    return p.sources[0].sheet


def _vor_groups(items: list[Item]) -> dict[tuple, list[Item]]:
    """Группы предметов по (файл, сравнимый текст, единица) для строк ВОР."""
    groups: dict[tuple, list[Item]] = {}
    for item in items:
        first = item.members[0]
        if _kind(first) != "vor":
            continue
        src = first.sources[0]
        groups.setdefault((src.file, sum_key(first), first.unit), []).append(item)
    return groups


def _other_sheet_note(item: Item, others: list[Item]) -> tuple[str, list[str]]:
    """Текст «также на листе …» и флаги для предмета с несколькими листами.

    В примечание попадают только те предметы группы, которые лежат на другом
    листе и имеют известное суммарное количество. Сумма берётся из первой
    позиции предмета: у предмета с привязанным чертежом в ``members`` есть ещё и
    чертёж, и его количество суммировать нельзя.
    """
    first = item.members[0]
    own_sheet = _sheet(first)
    parts: list[str] = []
    for other in others:
        if other is item:
            continue
        if _sheet(other.members[0]) == own_sheet:
            continue
        total = other.members[0].quantity
        if total is None:
            continue
        unit = other.members[0].unit or ""
        parts.append(f"также на листе «{_sheet(other.members[0])}»: {total:g} {unit}".strip())
    if not parts:
        return "", list(first.flags)
    note = "; ".join([*([first.note] if first.note else []), *parts])
    flags = [*first.flags]
    if "other_sheets" not in flags:
        flags.append("other_sheets")
    return note, flags


def sum_within(positions: list[Position], links: dict[int, int]) -> list[Item]:
    """Собрать предметы перечня суммированием позиций внутри области.

    Строки ВОР, к которым привязан чертёж или опросный лист, всегда образуют
    отдельный предмет и к другим строкам не добавляются. Остальные позиции
    группируются по области, сравнимому тексту и единице; к предмету строки ВОР
    добавляется привязанная к ней позиция, а один материал на нескольких листах
    одной книги получает пометку ``other_sheets``.

    Args:
        positions: Позиции перечня в порядке следования.
        links: Результат :func:`link_by_code`: индекс привязанной позиции —
            индекс строки ВОР.

    Returns:
        Список предметов в порядке первого появления группы.
    """
    linked_rows = set(links.values())
    groups: dict[tuple, list[Position]] = {}
    order: list[tuple] = []

    for index, p in enumerate(positions):
        if index in links:
            continue
        if _kind(p) == "vor" and index in linked_rows:
            key = ("vor", index)
        else:
            key = (_area(p), sum_key(p), p.unit)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(p)

    items: list[Item] = []
    for key in order:
        members = groups[key]
        first = members[0].model_copy(update={"quantity": _total(members)})
        item_members: list[Position] = [first]
        rows: list[list[Position]] = [list(members)]
        if key[0] == "vor":
            for index, row_index in links.items():
                if row_index != key[1]:
                    continue
                linked = positions[index]
                item_members.append(linked.model_copy())
                rows.append([linked])
        items.append(Item(members=item_members, rows=rows))

    for group in _vor_groups(items).values():
        sheets = {_sheet(item.members[0]) for item in group}
        if len(sheets) < 2:
            continue
        for item in group:
            note, flags = _other_sheet_note(item, group)
            if "other_sheets" not in flags:
                flags = [*flags, "other_sheets"]
            update: dict[str, object] = {"flags": flags}
            if note:
                update["note"] = note
            item.members[0] = item.members[0].model_copy(update=update)

    return items

