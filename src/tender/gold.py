"""Loader for the reference ("gold") estimate sheet of a tender workbook."""

from __future__ import annotations

import logging
import math
import re
from collections.abc import Iterator
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from typing import Any

import openpyxl

from tender.book_layout import GROUP, group_title, total_heading
from tender.gold_sites import (
    NUMBER_HEADERS, QTY_TITLE, RESULT_HEADERS, SheetIssue, SiteRow, site_rows,
)
from tender.normalize import norm_text, norm_unit, split_name_mark
from tender.schema import Category, GoldQuantity, Position, PositionList, SourceRef

# Worksheet that stores the reference estimate.
SHEET_NAME = "Мат"

# Имя листа книги сметчика: «Мат», «Мат (2)», «Мат_изм», но не «Материалы».
_MAT_SHEET_RE = re.compile(r"мат(?![а-яё])")

# Смещения внутри основных граф B–E (в собственной выгрузке A–D).
# Примечание и объект определяются по текущей шапке в site_rows.
COL_NAME = 1
COL_UNIT = 2
COL_QUANTITY = 3

# Подстрока заголовка таблицы: ячейка количества вида «кол-во, ед.».
_QTY_HEADER_PREFIX = "кол"
_EQUIPMENT_PREFIX = "ОБОРУДОВАНИЕ"

def _is_empty(value: object) -> bool:
    """Return ``True`` when a cell holds no value (``None`` or an empty string)."""
    return value is None or value == ""


def _cell(row: tuple[Any, ...], index: int) -> Any:
    """Return the value of column ``index``, tolerating short rows."""
    return row[index] if len(row) > index else None


# Группа тысяч бывает дополнена нулями. Одиночный ноль сохраняем для дробей.
_AMBIGUOUS = re.compile(r"[+-]?(?:[1-9]|[0-9]{2,3})[.,][0-9]{3}")
# Для ДД.ММ без явной маски даты нужен ведущий ноль дня: 12.05 бывает дробью.
_DATE_LIKE = re.compile(r"0[1-9]\.(?:0[1-9]|1[0-2])|(?:0[1-9]|1[0-2])\.(?:19|20)[0-9]{2}")
_DATE_FORMAT = re.compile(r'=TEXT\(.+[,;]\s*"(?:DD?\.MM?|MM?\.YYYY)"\s*\)', re.I | re.S)
_NUMBER = re.compile(r"[+-]?(?:[0-9]+|[1-9][0-9]{0,2}(?:[ \u00a0\u202f][0-9]{3})+)(?:[.,][0-9]+)?")
_LOG = logging.getLogger(__name__)


def _parse_quantity(
    value: Any, kind: str, formula: str = ""
) -> tuple[float | None, str | None, str | None]:
    """Количество, способ чтения и предупреждение для проверки."""
    if kind == "e":
        return None, None, "ошибка Excel"
    if value is None or isinstance(value, str) and not value.strip():
        return None, None, "количество отсутствует"
    if isinstance(value, bool):
        return None, None, "логическое значение"
    if kind == "d":
        return None, None, "дата или время"
    if isinstance(value, str):
        text = value.strip()
        if _DATE_FORMAT.fullmatch(formula) or _DATE_LIKE.fullmatch(text):
            return None, None, "возможна текстовая дата вместо количества"
        if not _NUMBER.fullmatch(text):
            return None, None, "текст нельзя однозначно преобразовать в число"
        number = Decimal("".join(text.split()).replace(",", "."))
        # У 00,000 оба прочтения разделителя дают один и тот же ноль.
        if not number.is_zero() and _AMBIGUOUS.fullmatch(text):
            return None, None, "неоднозначный разделитель дроби или тысяч"
        method = "число из текста"
    elif isinstance(value, (int, float)):
        number = Decimal(str(value))
        method = "число Excel"
    else:
        return None, None, "неподдерживаемый тип значения"

    quantity = float(number)
    if not math.isfinite(quantity):
        return None, None, "число вне допустимого диапазона"
    # JSON и сверка используют float. Проверяем обратную десятичную запись.
    if Decimal(str(quantity)) != number:
        return None, None, "преобразование изменило бы точность количества"
    warning = None
    if quantity == 0:
        warning = "явно указан ноль"
    elif quantity < 0:
        warning = "отрицательное количество"
    return quantity, method, warning


def _quantity(original: Any, result: Any, address: str) -> tuple[float | None, GoldQuantity]:
    """Обе ячейки относятся к одному адресу, с формулой и с её кэшем."""
    raw = original.value
    formula = original.data_type == "f"
    if formula and not isinstance(raw, str):
        # Массивная формула или таблица данных Excel.
        raw = getattr(raw, "text", None) or str(dict(raw))
    info = GoldQuantity(
        cell=address,
        raw=str(raw) if raw is not None else None,
        data_type=original.data_type if raw is not None else None,
    )
    if formula:
        if result.value is None:
            info.warning = "формула без сохранённого результата"
            return None, info
        info.cached = str(result.value)
        info.cached_type = result.data_type
    quantity, info.method, info.warning = _parse_quantity(
        result.value, result.data_type, raw if formula else ""
    )
    return quantity, info


def _table_rows(sheet: Any, originals: Any) -> Iterator[tuple[int, tuple[Any, ...], Any, Any, str]]:
    """Значения в порядке B..E, исходная ячейка количества, результат и графа."""
    first = next(sheet.iter_rows(max_row=1, max_col=len(RESULT_HEADERS), values_only=True), ())
    own = tuple(first) == RESULT_HEADERS
    start, left, right, column = (2, 1, 4, "D") if own else (1, 2, 5, "E")
    values = sheet.iter_rows(min_row=start, min_col=left, max_col=right)
    index = left + COL_QUANTITY
    raw = originals.iter_rows(min_row=start, min_col=index, max_col=index)
    for number, (cells, (original,)) in enumerate(zip(values, raw, strict=True), start):
        row = tuple(cell.value for cell in cells)
        yield number, row, original, cells[COL_QUANTITY], f"{column}{number}"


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
    with (
        closing(openpyxl.load_workbook(source, data_only=True, read_only=True, keep_links=False)) as book,
        closing(openpyxl.load_workbook(source, read_only=True, keep_links=False)) as originals,
    ):
        sheet_name = _choose_sheet(book.sheetnames, source.name)
        sheet, raw = book[sheet_name], originals[sheet_name]
        positions = read_gold_sheet(sheet, raw, source.name)
        return PositionList(tender=tender, origin="gold", positions=positions)


def read_gold_sheet(sheet: Any, originals: Any, file_name: str) -> list[Position]:
    """Сформировать эталон только после проверки итогов и граф примечаний."""
    issues: list[SheetIssue] = []
    positions = [r.position for r in read_gold_rows(sheet, originals, file_name, issues)]
    for issue in issues:
        if issue.prevent_import:
            raise ValueError(f"Лист «{sheet.title}», строка {issue.row} — {issue.reason}")
    return positions


def read_gold_rows(
    sheet: Any, originals: Any, file_name: str, issues: list[SheetIssue],
    review: list[SheetIssue] | None = None, service: list[SheetIssue] | None = None,
) -> Iterator[SiteRow]:
    """Общий поток строк с источниками для анализа и импорта."""
    # В XML границы могут как скрывать позиции, так и включать миллионы
    # пустых ячеек. Оба потока читаем по фактическим строкам до конца листа.
    sheet.reset_dimensions()
    originals.reset_dimensions()
    sheet_name = sheet.title
    positions: list[Position] = []
    group: str | None = None
    section: str | None = None

    rows = _table_rows(sheet, originals)
    for row_number, row, original, result, address in rows:
        name_cell = _cell(row, COL_NAME)
        unit_cell = _cell(row, COL_UNIT)
        quantity_cell = _cell(row, COL_QUANTITY)

        text = name_cell.strip() if isinstance(name_cell, str) else ""

        # (1) Group header: switch the group and drop the current section.
        # Заголовок группы пишется в колонку C и не имеет номера в колонке B.
        number = _cell(row, 0)
        combined = (group_title(text) and QTY_TITLE.fullmatch(str(quantity_cell).strip())
                    and (_is_empty(number) or str(number).strip().lower() in NUMBER_HEADERS))
        if combined or GROUP.match(text) and _is_empty(number):
            group = text
            section = None
            continue

        # (2) Rows without a textual name carry no position data.
        if not isinstance(name_cell, str) or not text:
            continue

        # Итог с единицей проверяем по предыдущим позициям в site_rows.
        if _is_empty(number) and _is_empty(unit_cell) and total_heading(text):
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
        quantity, info = _quantity(original, result, address)
        if info.warning:
            _LOG.warning(
                "Проверьте количество, лист «%s», %s — %s", sheet_name, info.cell, info.warning
            )
        unit_text = "" if _is_empty(unit_cell) else str(unit_cell).strip()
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
                    if group is not None and group.upper().startswith(_EQUIPMENT_PREFIX)
                    else Category.MATERIAL
                ),
                group=group,
                section=section,
                sources=[
                    SourceRef(
                        file=file_name,
                        sheet=sheet_name,
                        row=row_number,
                        snippet=text[:300],
                        gold_quantity=info,
                    )
                ],
            )
        )

    yield from site_rows(sheet, originals, positions, issues, review, service)
