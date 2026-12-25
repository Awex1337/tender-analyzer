"""Собрать файл пробы: перечень, верные ответы из книги и ручного разбора, вопросы."""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

import openpyxl

from tender.config import gold_dir, work_dir
from tender.evaluate import evaluate
from tender.ingest.inventory import load_inventory
from tender.schema import Position, load_positions

from .candidates import part_questions, twin_questions
from .data import ProbeTender, Row, Truth
from .passport import about_tender

#: Начало причины в таблице разбора и что оно значит.
_CAUSES = {
    "1а": Truth.SAME_VOLUME,
    "1б": Truth.TWIN,
    "2.": Truth.PART,
    "3.": Truth.OTHER_NAME,
    "4.": Truth.NOT_IN_BOOK,
    "5.": Truth.NOT_SUPPLY,
    "6.": Truth.UNCLEAR,
}
_SHEET = "Строки"
_PAIR_PREFIX = "строка перечня: "
_PAIR_RE = re.compile(r"(.*?)\s*,\s*(None|[\d.]+)\s*(?:None|[^\s,]*)", re.DOTALL)
#: В таблице разбора длинное название парной строки обрезано, марка после него целая.
_CUT_NAME = 40

Key = tuple[str, str, float | None, str | None]


def _key(position: Position) -> Key:
    """Чем строка перечня узнаётся в таблице разбора."""
    return (
        position.name.strip(),
        (position.mark or "").strip(),
        position.quantity,
        position.unit,
    )


def _plain(text: str) -> str:
    """Название без пробелов и без учёта регистра."""
    return re.sub(r"\s+", "", text).lower()


def read_causes(path: Path, title: str) -> list[tuple[Key, Truth, str]]:
    """Строки разбора по тендеру: ключ, причина и название парной строки перечня."""
    book = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        found = []
        for cells in book[_SHEET].iter_rows(min_row=2, values_only=True):
            if cells[1] != title:
                continue
            name, mark, quantity, unit = cells[3:7]
            key = (
                str(name).strip(),
                str(mark or "").strip(),
                None if quantity is None else float(quantity),
                unit,
            )
            pair = str(cells[8] or "")
            pair = pair.removeprefix(_PAIR_PREFIX) if pair.startswith(_PAIR_PREFIX) else ""
            found.append((key, _CAUSES[str(cells[2])[:2]], pair))
        return found
    finally:
        book.close()


def _place(position: Position) -> str:
    """Документы и страницы строки, не больше трёх."""
    places = []
    for source in position.sources[:3]:
        name = Path(source.file).stem
        places.append(f"{name}, с. {source.page}" if source.page else name)
    return "; ".join(dict.fromkeys(places))


def _row(position: Position) -> Row:
    source = position.sources[0] if position.sources else None
    heading = position.group or position.section or (source.sheet_title if source else None) or ""
    text = (source.snippet if source else None) or ""
    return Row(position=position, place=_place(position), text=text, heading=heading)


def label(rows: list[Row], extras: list[Position], causes: list[tuple[Key, Truth, str]]) -> None:
    """Проставить верные ответы. Лишняя строка без причины или наоборот — ошибка данных."""
    left = Counter(key for key, _, _ in causes)
    if left != Counter(map(_key, extras)):
        raise ValueError("перечень и таблица разбора разошлись: соберите перечень заново")
    extra_ids = {id(position) for position in extras}
    waiting = list(causes)
    for index, row in enumerate(rows):
        row.item = index
    pairs: list[tuple[int, str]] = []
    for index, row in enumerate(rows):
        if id(row.position) not in extra_ids:
            continue
        at = next(i for i, cause in enumerate(waiting) if cause[0] == _key(row.position))
        _, row.truth, pair = waiting.pop(at)
        if pair:
            pairs.append((index, pair))
    for index, pair in pairs:
        for other, row in enumerate(rows):
            if other != index and _is_named(pair, row.position):
                _same_item(rows, index, other)


def _is_named(pair: str, position: Position) -> bool:
    """Эту ли строку перечня назвала таблица разбора: «название марка, 2.0 шт»."""
    match = _PAIR_RE.fullmatch(pair.strip())
    if match is None or match.group(2) != str(position.quantity):
        return False
    named, name, mark = map(_plain, (match.group(1), position.name, position.mark or ""))
    if named == name + mark:
        return True
    rest = named.removesuffix(mark)
    return named.endswith(mark) and len(rest) >= _CUT_NAME and name.startswith(rest)


def _same_item(rows: list[Row], left: int, right: int) -> None:
    """Объединить номера изделий двух строк."""
    old, new = rows[left].item, rows[right].item
    for row in rows:
        if row.item == old:
            row.item = new


def prepare_tender(slug: str, title: str, causes: Path) -> ProbeTender:
    """Собрать один тендер из рабочей папки, книги и таблицы разбора."""
    work = work_dir(slug)
    result = load_positions(work / "result.json")
    book = load_positions(gold_dir() / f"{slug}.json")
    rows = [_row(position) for position in result.positions]
    label(rows, evaluate(book, result).extras, read_causes(causes, title))
    return ProbeTender(
        name=slug,
        about=about_tender(load_inventory(work / "inventory.json"), work / "files"),
        rows=rows,
        book=book.positions,
        twins=twin_questions(rows),
        parts=part_questions(rows),
    )
