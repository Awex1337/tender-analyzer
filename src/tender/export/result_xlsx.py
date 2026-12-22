"""Экспорт сводного результата сверки в книгу ``result.xlsx``.

Книга повторяет форму исходного сметного листа («Мат»), поэтому её можно
загрузить обратно через :func:`tender.gold.load_gold`, и добавляет рабочие
листы: «Проверка» (спорные позиции), «Отброшено», «Состав узлов» и
«Работы и демонтаж».
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.styles import Font

from tender.extract.base import MachineItem, WorkItem
from tender.schema import Category, NodeDetail, Position, RejectedPosition

__all__ = ["export_result_xlsx"]

# Листы книги результата.
SHEET_MAT = "Мат"
SHEET_CHECK = "Проверка"
SHEET_REJECTED = "Отброшено"
SHEET_NODES = "Состав узлов"
SHEET_WORKS = "Работы и демонтаж"

# Заголовки листа «Мат»: колонка A остаётся пустой, данные идут с B.
_MAT_HEADERS: tuple[str, ...] = ("", "№", "Наименование", "Единица", "Количество", "Цена", "", "", "Примечание")

# Заголовки остальных листов.
_CHECK_HEADERS: tuple[str, ...] = (
    "Наименование",
    "Единица",
    "Количество",
    "Что проверить",
    "Количества в документах",
    "Файл",
    "Лист / страница",
    "Таблица",
    "Строка",
    "Текст источника",
)
_REJECTED_HEADERS: tuple[str, ...] = ("Наименование", "Количество", "Единица", "Причина", "Источник")
_NODES_HEADERS: tuple[str, ...] = ("Узел", "Число узлов", "Элемент", "Количество на узел", "Единица", "Источник")
_WORKS_HEADERS: tuple[str, ...] = (
    "Вид",
    "Наименование",
    "Единица",
    "Количество",
    "Файл",
    "Лист / страница",
    "Таблица",
    "Строка",
    "Примечание",
)

# Группы листа «Мат»: категория и подпись строки-заголовка группы.
_GROUPS: tuple[tuple[Category | None, str], ...] = (
    (Category.EQUIPMENT, "ОБОРУДОВАНИЕ 1"),
    (None, "МАТЕРИАЛ"),
)

# Пустая единица измерения показывается длинным тире.
_NO_UNIT = "—"
_CUSTOMER_NOTE = "оборудование Заказчика"
_TOTAL_LABEL = "ИТОГО"

# Флаги, которые не считаются признаком необходимости ручной проверки.
_IGNORED_CHECK_FLAGS = frozenset({"summed"})

# Порог уверенности, ниже которого позиция попадает на лист «Проверка».
_CONFIDENCE_LIMIT = 0.6

# Русские пояснения к флагам и расхождению количеств.
_FLAG_TEXTS: dict[str, str] = {
    "node_multiplied": "количество умножено на число узлов",
    "node_metal": "масса узла по чертежу",
    "unit_default": "единица подставлена",
    "category_llm": "категория от модели",
    "units_differ": "в документах разные единицы",
    "ocr": "прочитано со скана",
    "not_in_supply": "возможно, не входит в поставку",
    "other_sheets": "есть на других листах ВОР",
}
_QTY_CONFLICT_TEXT = "количества в документах расходятся"
_NO_QUANTITY_TEXT = "количество не указано"

# Вид строки на листе «Работы и демонтаж».
_WORK_KIND = "работа"
_MACHINE_KIND = "машина"
_DEMOUNT_KIND = "демонтаж"


def _name_with_mark(position: Position) -> str:
    """Наименование с маркой; марка не дублируется, если уже есть в наименовании."""
    name = position.name.strip()
    mark = (position.mark or "").strip()
    if not mark or mark.lower() in name.lower():
        return name
    return f"{name} {mark}".strip()


def _unit_or_dash(position: Position) -> str:
    """Единица измерения или длинное тире, если она не определена."""
    return position.unit or position.unit_raw or _NO_UNIT


def _note(position: Position) -> str:
    """Примечание позиции; для оборудования Заказчика добавляется его пометка."""
    parts = [position.note.strip()] if position.note and position.note.strip() else []
    if position.customer_supplied:
        parts.append(_CUSTOMER_NOTE)
    return "; ".join(parts)


def _source(position: Position) -> Any:
    """Первый источник позиции или ``None``, если источников нет."""
    return position.sources[0] if position.sources else None


def _sheet_page(source: Any) -> str:
    """«Лист / страница» источника: лист, страница или оба значения."""
    if source is None:
        return ""
    sheet = source.sheet or ""
    page = source.page
    if sheet and page:
        return f"{sheet} / стр. {page}"
    return str(sheet or page or "")


def _quantity_variants(position: Position) -> str:
    """Количества по источникам в виде ``файл: значение``."""
    return "; ".join(f"{file}: {value}" for file, value in position.quantity_by_source.items())


def _check_reasons(position: Position) -> list[str]:
    """Перечень причин попасть на лист «Проверка» для позиции."""
    reasons: list[str] = []
    if position.confidence is not None and position.confidence < _CONFIDENCE_LIMIT:
        reasons.append(f"уверенность {position.confidence:.2f}")
    if position.qty_conflict:
        reasons.append(_QTY_CONFLICT_TEXT)
    if position.quantity is None:
        reasons.append(_NO_QUANTITY_TEXT)
    for flag in position.flags:
        if flag in _IGNORED_CHECK_FLAGS:
            continue
        reasons.append(_FLAG_TEXTS.get(flag, flag))
    return reasons


def _needs_check(position: Position) -> bool:
    """Позиция требует ручной проверки: слабая уверенность, спор или значимый флаг."""
    if _check_reasons(position):
        return True
    return any(flag not in _IGNORED_CHECK_FLAGS for flag in position.flags)


def _write_headers(sheet: openpyxl.worksheet.worksheet.Worksheet, headers: tuple[str, ...]) -> None:
    """Записать строку заголовков и выделить её полужирным."""
    for column, title in enumerate(headers, start=1):
        sheet.cell(row=1, column=column, value=title).font = Font(bold=True)


def _write_mat_sheet(book: openpyxl.Workbook, positions: list[Position]) -> None:
    """Лист «Мат»: группы оборудования и материалов с итогами по каждой группе."""
    sheet = book.create_sheet(SHEET_MAT)
    _write_headers(sheet, _MAT_HEADERS)

    row = 2
    for category, title in _GROUPS:
        if category is Category.EQUIPMENT:
            group = [
                position
                for position in positions
                if position.category == Category.EQUIPMENT
            ]
        else:
            # В материалы попадает всё остальное, включая позиции без категории,
            # чтобы ни одна позиция не пропала из выгрузки.
            group = [
                position
                for position in positions
                if position.category != Category.EQUIPMENT
            ]
        sheet.cell(row=row, column=3, value=title).font = Font(bold=True)
        row += 1

        for number, position in enumerate(group, start=1):
            # Колонка A остаётся пустой: загрузчик «Мат» читает срез B..I.
            sheet.cell(row=row, column=2, value=number)
            sheet.cell(row=row, column=3, value=_name_with_mark(position))
            sheet.cell(row=row, column=4, value=_unit_or_dash(position))
            sheet.cell(row=row, column=5, value=position.quantity)
            sheet.cell(row=row, column=9, value=_note(position) or None)
            row += 1

        sheet.cell(row=row, column=3, value=_TOTAL_LABEL).font = Font(bold=True)
        sheet.cell(row=row, column=5, value=sum(p.quantity or 0 for p in group)).font = Font(bold=True)
        row += 1


def _write_check_sheet(book: openpyxl.Workbook, positions: list[Position]) -> None:
    """Лист «Проверка»: позиции, которые нужно сверить вручную."""
    sheet = book.create_sheet(SHEET_CHECK)
    _write_headers(sheet, _CHECK_HEADERS)

    row = 2
    for position in positions:
        if not _needs_check(position):
            continue
        source = _source(position)
        sheet.cell(row=row, column=1, value=_name_with_mark(position))
        sheet.cell(row=row, column=2, value=_unit_or_dash(position))
        sheet.cell(row=row, column=3, value=position.quantity)
        sheet.cell(row=row, column=4, value="; ".join(_check_reasons(position)))
        sheet.cell(row=row, column=5, value=_quantity_variants(position) or None)
        sheet.cell(row=row, column=6, value=source.file if source else None)
        sheet.cell(row=row, column=7, value=_sheet_page(source) or None)
        sheet.cell(row=row, column=8, value=source.table if source else None)
        sheet.cell(row=row, column=9, value=source.row if source else None)
        sheet.cell(row=row, column=10, value=source.snippet if source else None)
        row += 1


def _write_rejected_sheet(book: openpyxl.Workbook, rejected: list[RejectedPosition]) -> None:
    """Лист «Отброшено»: позиции, снятые при сверке, с причиной снятия."""
    sheet = book.create_sheet(SHEET_REJECTED)
    _write_headers(sheet, _REJECTED_HEADERS)

    row = 2
    for item in rejected:
        position = item.position
        source = _source(position)
        sheet.cell(row=row, column=1, value=_name_with_mark(position))
        sheet.cell(row=row, column=2, value=position.quantity)
        sheet.cell(row=row, column=3, value=_unit_or_dash(position))
        sheet.cell(row=row, column=4, value=item.reason)
        sheet.cell(row=row, column=5, value=_sheet_page(source) or None)
        row += 1


def _write_nodes_sheet(book: openpyxl.Workbook, details: list[NodeDetail]) -> None:
    """Лист «Состав узлов»: элемент состава и его количество на один узел."""
    sheet = book.create_sheet(SHEET_NODES)
    _write_headers(sheet, _NODES_HEADERS)

    row = 2
    for detail in details:
        position = detail.position
        source = _source(position)
        sheet.cell(row=row, column=1, value=detail.node)
        sheet.cell(row=row, column=2, value=detail.count)
        sheet.cell(row=row, column=3, value=_name_with_mark(position))
        sheet.cell(row=row, column=4, value=position.quantity)
        sheet.cell(row=row, column=5, value=_unit_or_dash(position))
        sheet.cell(row=row, column=6, value=_sheet_page(source) or None)
        row += 1


def _write_works_sheet(
    book: openpyxl.Workbook,
    works: list[WorkItem],
    machines: list[MachineItem],
    dismantled: list[Position],
) -> None:
    """Лист «Работы и демонтаж»: работы, техника и демонтируемое оборудование."""
    sheet = book.create_sheet(SHEET_WORKS)
    _write_headers(sheet, _WORKS_HEADERS)

    row = 2
    for work in works:
        sheet.cell(row=row, column=1, value=_WORK_KIND)
        sheet.cell(row=row, column=2, value=work.name)
        sheet.cell(row=row, column=3, value=work.unit or _NO_UNIT)
        sheet.cell(row=row, column=4, value=work.quantity)
        sheet.cell(row=row, column=5, value=work.file or None)
        sheet.cell(row=row, column=6, value=work.sheet or None)
        sheet.cell(row=row, column=7, value=None)
        sheet.cell(row=row, column=8, value=work.row)
        sheet.cell(row=row, column=9, value=work.section or None)
        row += 1

    for machine in machines:
        sheet.cell(row=row, column=1, value=_MACHINE_KIND)
        sheet.cell(row=row, column=2, value=_name_with_mark(machine))
        sheet.cell(row=row, column=3, value=_NO_UNIT)
        sheet.cell(row=row, column=4, value=machine.quantity)
        sheet.cell(row=row, column=5, value=machine.file or None)
        sheet.cell(row=row, column=6, value=None)
        sheet.cell(row=row, column=7, value=machine.table)
        sheet.cell(row=row, column=8, value=machine.row)
        sheet.cell(row=row, column=9, value=machine.purpose or None)
        row += 1

    for position in dismantled:
        source = _source(position)
        sheet.cell(row=row, column=1, value=_DEMOUNT_KIND)
        sheet.cell(row=row, column=2, value=_name_with_mark(position))
        sheet.cell(row=row, column=3, value=_unit_or_dash(position))
        sheet.cell(row=row, column=4, value=position.quantity)
        sheet.cell(row=row, column=5, value=source.file if source else None)
        sheet.cell(row=row, column=6, value=_sheet_page(source) or None)
        sheet.cell(row=row, column=7, value=source.table if source else None)
        sheet.cell(row=row, column=8, value=source.row if source else None)
        sheet.cell(row=row, column=9, value=_note(position) or None)
        row += 1


def export_result_xlsx(
    positions: list[Position],
    rejected: list[RejectedPosition],
    details: list[NodeDetail],
    works: list[WorkItem],
    machines: list[MachineItem],
    dismantled: list[Position],
    path: str | Path,
) -> Path:
    """Записать результат сверки в книгу ``result.xlsx`` и вернуть её путь.

    Лист «Мат» повторяет форму исходного сметного листа, остальные листы —
    рабочие: спорные позиции, отброшенные позиции, состав узлов и работы.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)

    book = openpyxl.Workbook()
    book.remove(book.active)
    try:
        _write_mat_sheet(book, positions)
        _write_check_sheet(book, positions)
        _write_rejected_sheet(book, rejected)
        _write_nodes_sheet(book, details)
        _write_works_sheet(book, works, machines, dismantled)
        book.save(target)
    finally:
        book.close()

    return target
