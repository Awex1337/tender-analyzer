"""Чистые функции главного экрана перечня: без Streamlit и без ввода-вывода.

Здесь собраны только преобразования данных: сбор строк из ``result.json`` и
правок, их фильтрация, цвет и подпись строки, разбор и формат количества.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum

from tender.edits import Edits, RowEdit, applied, row_order
from tender.normalize import norm_text
from tender.review import job_kind, name_with_mark, needs_check
from tender.schema import Category, Position, is_supply

__all__ = [
    "Part",
    "Row",
    "build_rows",
    "filter_rows",
    "in_file",
    "matches",
    "matches_position",
    "part_rows",
    "row_group",
    "row_color",
    "row_mark",
    "parse_quantity",
    "format_quantity",
]

# Цвет причины проверки: расхождение количеств и остальное; цвет строки Заказчика.
QTY_CONFLICT_COLOR = "#ff8f85"
NEEDS_CHECK_COLOR = "#f7d98b"
CUSTOMER_COLOR = "#b3aea0"

MARK_ADDED = "добавлено"
MARK_EDITED = "изменено"
MARK_CHECKED = "проверено"

# Сообщение об ошибке разбора количества.
BAD_QUANTITY = "Количество должно быть числом"

# Допустимое написание числа: цифры и необязательная дробная часть через точку.
QUANTITY_RE = re.compile(r"\d+(?:\.\d+)?")


class Part(str, Enum):
    """Часть перечня: поставка, работы и машины правятся и считаются отдельно."""

    SUPPLY = "Оборудование и материалы"
    WORKS = "Работы"
    MACHINES = "Машины"

    def holds(self, position: Position) -> bool:
        """True, если строка относится к этой части."""
        if self is Part.SUPPLY:
            return is_supply(position)
        return position.category is (Category.WORK if self is Part.WORKS else Category.MACHINE)


@dataclass(slots=True)
class Row:
    """Одна строка главного экрана: позиция и признаки правки.

    ``index`` — номер позиции в ``result.json``, ``added_no`` — номер в
    ``edits.added``; у добавленной строки ``index`` равен ``None``, у
    исходной — ``added_no`` равен ``None``. ``apart`` — строку вынесли из состава.
    """

    index: int | None
    added_no: int | None
    position: Position
    edited: bool = False
    checked: bool = False
    apart: bool = False


def build_rows(positions: list[Position], edits: Edits) -> list[Row]:
    """Строки перечня по порядку, добавленные на своих местах; удалённые пропущены.

    Для строки с правкой позиция берётся из ``applied``, ``edited`` равен
    ``row_edit.after is not None``, ``checked`` — ``row_edit.checked``.
    """
    by_index: dict[int, RowEdit] = {row.index: row for row in edits.rows}
    rows: list[Row] = []
    for index, added_no in row_order(len(positions), edits):
        if index is None:
            added = edits.added[added_no]
            if not added.deleted:
                rows.append(Row(index=None, added_no=added_no, position=added.plain()))
            continue
        position = positions[index]
        row = by_index.get(index)
        if row is None:
            rows.append(Row(index=index, added_no=None, position=position))
            continue
        if row.deleted:
            continue
        rows.append(
            Row(
                index=index,
                added_no=None,
                position=applied(position, row),
                edited=row.after is not None,
                checked=row.checked,
                apart=row.apart,
            )
        )
    return rows


def part_rows(rows: list[Row], part: Part) -> list[Row]:
    """Строки одной части перечня в прежнем порядке."""
    return [row for row in rows if part.holds(row.position)]


def row_group(position: Position) -> str:
    """Группа строки: раздел документа у поставки, вид у работы и машины."""
    return position.group or "" if is_supply(position) else job_kind(position)


def matches(text: str, *fields: str | None) -> bool:
    """Все слова запроса есть в полях; регистр, порядок слов и лишние пробелы не важны."""
    haystack = norm_text(" ".join(field for field in fields if field))
    return all(word in haystack for word in norm_text(text).split())


def matches_position(position: Position, text: str) -> bool:
    """Поиск по наименованию, марке, примечанию и объекту.

    Имя файла не ищется: запрос «кабель» нашёл бы все строки файла «Кабельный журнал».
    Для файла есть свой отбор.
    """
    return matches(text, name_with_mark(position), position.note, position.site)


def in_file(position: Position, file: str | None) -> bool:
    """Есть ли строка в файле ``file``; ``None`` — подходит любой."""
    return file is None or any(source.file == file for source in position.sources)


def filter_rows(
    rows: list[Row],
    only_check: bool = False,
    category: object | None = None,
    group: object | None = None,
    text: str = "",
    file: str | None = None,
) -> list[Row]:
    """Отбор строк: только спорные, по категории, группе, тексту поиска и файлу.

    ``None`` в ``category``, ``group`` и ``file`` означает «любая», пустой ``text`` —
    «искать не надо». Порядок строк сохраняется, исходный список не меняется.
    """
    result: list[Row] = []
    for row in rows:
        if only_check and not needs_check(row.position):
            continue
        if category is not None and row.position.category != category:
            continue
        if group is not None and row_group(row.position) != group:
            continue
        if not in_file(row.position, file) or not matches_position(row.position, text):
            continue
        result.append(row)
    return result


def row_color(row: Row) -> str | None:
    """Цвет текста строки по приоритету: расхождение, спорность, Заказчик."""
    position = row.position
    if position.qty_conflict:
        return QTY_CONFLICT_COLOR
    if needs_check(position):
        return NEEDS_CHECK_COLOR
    if position.customer_supplied:
        return CUSTOMER_COLOR
    return None


def row_mark(row: Row) -> str:
    """Подпись строки: «добавлено» либо «изменено» и/или «проверено» через «; »."""
    if row.added_no is not None:
        return MARK_ADDED
    marks: list[str] = []
    if row.edited:
        marks.append(MARK_EDITED)
    if row.checked:
        marks.append(MARK_CHECKED)
    return "; ".join(marks)


def parse_quantity(text: str) -> float | None:
    """Число из пользовательского ввода; пустая строка даёт ``None``.

    Пробелы (в том числе неразрывные) убираются, запятая становится точкой.
    Всё, что не является простым числом, вызывает ``ValueError``.
    """
    cleaned = re.sub(r"\s+", "", text).replace(",", ".")
    if not cleaned:
        return None
    if not QUANTITY_RE.fullmatch(cleaned):
        raise ValueError(BAD_QUANTITY)
    return float(cleaned)


def format_quantity(value: float | None) -> str:
    """Число для показа: без нулей на конце, с запятой как разделителем."""
    if value is None:
        return ""
    text = f"{value:.6f}".rstrip("0").rstrip(".")
    return text.replace(".", ",")
