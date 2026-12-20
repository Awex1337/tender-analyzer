"""Выгрузка перечня позиций в книгу Excel с одним листом «Мат»."""

from __future__ import annotations

from pathlib import Path

import openpyxl

from tender.schema import Position

__all__ = ["export_mat_xlsx"]

# Название единственного листа книги.
_SHEET_NAME = "Мат"

# Строка заголовков: порядок колонок зафиксирован и не меняется.
_HEADERS = (
    "№",
    "Наименование",
    "Ед.",
    "Кол-во",
    "Категория",
    "Группа",
    "Примечание",
    "Источник",
)

# Русские написания категорий; пустая категория даёт пустую ячейку.
_CATEGORY_LABELS = {"equipment": "оборудование", "material": "материал"}


def _name_with_mark(position: Position) -> str:
    """Наименование позиции вместе с маркой, если она в него ещё не входит."""
    mark = position.mark
    if not mark or mark in position.name:
        return position.name
    return f"{position.name} {mark}"


def _category_label(position: Position) -> str:
    """Категория позиции по-русски; ``''`` для позиции без категории."""
    if position.category is None:
        return ""
    return _CATEGORY_LABELS.get(position.category.value, "")


def _source_text(position: Position) -> str:
    """Источники позиции одной строкой: файл, лист, таблица и строка."""
    parts: list[str] = []
    for source in position.sources:
        piece = source.file
        if source.sheet:
            piece += f" / лист {source.sheet}"
        if source.table:
            piece += f" / табл. {source.table}"
        if source.row:
            piece += f" / стр. {source.row}"
        parts.append(piece)
    return "; ".join(parts)


def export_mat_xlsx(positions: list[Position], path: Path) -> None:
    """Записать ``positions`` в книгу ``path`` на лист «Мат».

    Родительские каталоги создаются по необходимости. Нумерация строк начинается
    с 1; категория пишется по-русски, источник — все :class:`~tender.schema.SourceRef`
    позиции через ``'; '``.

    Args:
        positions: Позиции перечня в порядке вывода.
        path: Путь к книге ``.xlsx`` (существующая перезаписывается).
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)

    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = _SHEET_NAME
    sheet.append(list(_HEADERS))

    for number, position in enumerate(positions, start=1):
        sheet.append(
            [
                number,
                _name_with_mark(position),
                position.unit or "",
                position.quantity,
                _category_label(position),
                position.group or "",
                position.note or "",
                _source_text(position),
            ]
        )

    workbook.save(target)
    workbook.close()
