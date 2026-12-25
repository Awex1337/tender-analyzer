"""Loader for the reference ("gold") estimate sheet of a tender workbook."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import openpyxl

from tender.normalize import norm_text, norm_unit, split_name_mark
from tender.schema import Category, Position, PositionList, SourceRef

# Worksheet that stores the reference estimate.
SHEET_NAME = "Мат"

# Имя листа книги сметчика: «Мат», «Мат (2)», «Мат_изм», но не «Материалы».
_MAT_SHEET_RE = re.compile(r"мат(?![а-яё])")

# Column offsets inside the ``B..I`` slice returned by ``iter_rows``:
# B=0 number, C=1 name, D=2 unit, E=3 quantity, I=7 price with VAT or note.
COL_NAME = 1
COL_UNIT = 2
COL_QUANTITY = 3
COL_NOTE = 7

# Заголовки листа «Мат» в книге, которую выгружает сама программа: таблица с колонки A.
RESULT_HEADERS = ("№", "Наименование", "Единица", "Количество", "Цена", "Примечание")

# Group headers are matched case sensitively, totals are not.
_GROUP_RE = re.compile(r"^(?:ОБОРУДОВАНИЕ\s+\d|МАТЕРИАЛ)")
_TOTAL_PREFIX = "итого"

# Подстрока заголовка таблицы: ячейка количества вида «кол-во, ед.».
_QTY_HEADER_PREFIX = "кол"
_EQUIPMENT_PREFIX = "ОБОРУДОВАНИЕ"
_CUSTOMER_HINT = "заказчик"

def _is_empty(value: object) -> bool:
    """Return ``True`` when a cell holds no value (``None`` or an empty string)."""
    return value is None or value == ""


def _cell(row: tuple[Any, ...], index: int) -> Any:
    """Return the value of column ``index``, tolerating short rows."""
    return row[index] if len(row) > index else None


def _table_rows(sheet: Any) -> Iterator[tuple[Any, ...]]:
    """Строки листа в порядке колонок ``B..I`` книги сметчика.

    Книга самой программы узнаётся по заголовкам, её колонки переставляются.
    """
    first = next(sheet.iter_rows(max_row=1, max_col=len(RESULT_HEADERS), values_only=True), ())
    if tuple(first) != RESULT_HEADERS:
        yield from sheet.iter_rows(min_col=2, max_col=9, values_only=True)
        return
    # Строка 1 — заголовки; пустая строка вместо неё сохраняет нумерацию.
    yield ()
    for row in sheet.iter_rows(min_row=2, max_col=len(RESULT_HEADERS), values_only=True):
        yield (*row[:-1], None, None, row[-1])


def mat_sheets(names: list[str]) -> list[str]:
    """Листы книги сметчика среди ``names`` в исходном порядке.

    Подходят «Мат» в любом регистре и его варианты с номером или пометкой;
    «Материалы» — обычный лист ведомости.
    """
    return [name for name in names if _MAT_SHEET_RE.match(name.strip().lower())]


def _choose_sheet(names: list[str], file_name: str) -> str:
    """Имя листа с позициями: точный «Мат», иначе единственный похожий."""
    if SHEET_NAME in names:
        return SHEET_NAME
    found = mat_sheets(names)
    if not found:
        raise ValueError(f"Лист «{SHEET_NAME}» не найден в книге {file_name}")
    if len(found) > 1:
        raise ValueError(
            f"В книге {file_name} несколько листов «{SHEET_NAME}»: {', '.join(found)}. "
            f"Оставьте один или назовите нужный «{SHEET_NAME}»"
        )
    return found[0]


def load_gold(xlsx_path: str | Path, tender: str) -> PositionList:
    """Read the reference estimate from the «Мат» sheet of ``xlsx_path``.

    The sheet mixes group headers, sub-headers and positions in a single column,
    so every row is classified by its content instead of by a fixed layout.
    Duplicate rows are kept as they are.
    """
    source = Path(xlsx_path)
    book = openpyxl.load_workbook(source, data_only=True, read_only=True)
    try:
        sheet_name = _choose_sheet(book.sheetnames, source.name)
        sheet = book[sheet_name]
        positions: list[Position] = []
        group: str | None = None
        section: str | None = None

        # Rows are numbered from 1, which matches the worksheet rows of the slice.
        for row_number, row in enumerate(_table_rows(sheet), start=1):
            name_cell = _cell(row, COL_NAME)
            unit_cell = _cell(row, COL_UNIT)
            quantity_cell = _cell(row, COL_QUANTITY)
            note_cell = _cell(row, COL_NOTE)

            text = name_cell.strip() if isinstance(name_cell, str) else ""

            # (1) Group header: switch the group and drop the current section.
            # Заголовок группы пишется в колонку C и не имеет номера в колонке B.
            if _GROUP_RE.match(text) and _is_empty(_cell(row, 0)):
                group = text
                section = None
                continue

            # (2) Rows without a textual name carry no position data.
            if not isinstance(name_cell, str) or not text:
                continue

            # (3) Totals are neither positions nor sections.
            if text.lower().startswith(_TOTAL_PREFIX):
                continue

            # (3a) A table header row: the quantity cell holds «кол-во, ед.» text.
            if isinstance(quantity_cell, str) and norm_text(quantity_cell).startswith(
                _QTY_HEADER_PREFIX
            ):
                continue

            # (4) A row with neither unit nor quantity is a sub-header.
            if _is_empty(unit_cell) and _is_empty(quantity_cell):
                section = text
                continue

            # (5) Everything else is a position.
            name, mark = split_name_mark(text)
            quantity: float | None = (
                float(quantity_cell)
                if isinstance(quantity_cell, (int, float))
                and not isinstance(quantity_cell, bool)
                else None
            )
            unit_text = "" if _is_empty(unit_cell) else str(unit_cell).strip()
            note: str | None = (
                note_cell.strip()
                if isinstance(note_cell, str) and note_cell.strip()
                else None
            )

            # Длинное тире — заполнитель пустой единицы в книге результата.
            has_unit = unit_text != "—"
            positions.append(
                Position(
                    name=name,
                    mark=mark,
                    quantity=quantity,
                    unit_raw=unit_text or None if has_unit else None,
                    unit=norm_unit(unit_text or None) if has_unit else None,
                    category=(
                        Category.EQUIPMENT
                        if group is not None and group.startswith(_EQUIPMENT_PREFIX)
                        else Category.MATERIAL
                    ),
                    group=group,
                    section=section,
                    customer_supplied=_CUSTOMER_HINT in (note or "").lower(),
                    note=note,
                    sources=[
                        SourceRef(
                            file=source.name,
                            sheet=sheet_name,
                            row=row_number,
                            snippet=text[:300],
                        )
                    ],
                )
            )

        # (6) Duplicates are not merged.
        return PositionList(tender=tender, origin="gold", positions=positions)
    finally:
        book.close()
