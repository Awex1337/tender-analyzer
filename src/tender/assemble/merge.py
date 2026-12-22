"""Сборка перечня в предметы: ранги источников и привязка чертежей к строкам ВОР."""

from __future__ import annotations

import re
from dataclasses import dataclass

from tender.assemble.compare import numbers, quantities_agree, sum_key
from tender.normalize import norm_text
from tender.schema import Position

__all__ = ["Item", "source_rank", "link_by_code"]

# Ранги источников: чертёж, таблица PDF, строка ВОР, опросный лист, текст.
_RANK_BY_KIND: dict[str, int] = {"docx": 1, "pdf": 2, "vor": 3, "quest": 4, "text": 5}

# Надбавка за скан с распознаванием.
_OCR_PENALTY = 10

# Слова имени минимум такой длины участвуют в префиксах.
_MIN_WORD_LEN = 4

# Длина префикса слова.
_PREFIX_LEN = 3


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
    return {re.sub(r"\\D", "", x) for x in sizes | set(rest)}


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
