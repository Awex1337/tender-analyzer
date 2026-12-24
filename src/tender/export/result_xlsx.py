"""Экспорт сводного результата сверки в книгу ``result.xlsx``.

Книга повторяет форму исходного сметного листа («Мат»), поэтому её можно
загрузить обратно через :func:`tender.gold.load_gold`, и добавляет рабочие
листы: «Проверка» (спорные позиции), «Отброшено», «Состав узлов»,
«Работы и демонтаж» и «Не разобрано».
"""

from __future__ import annotations

from pathlib import Path

import openpyxl
from openpyxl.styles import Font

from tender.extract.base import MachineItem, WorkItem
from tender.leftovers import LeftItem, LeftView, gap_place, plain_text
from tender.review import (
    NO_UNIT,
    check_reasons,
    first_source,
    name_with_mark,
    needs_check,
    note_text,
    source_place,
    quantity_variants,
    sheet_page,
    unit_or_dash,
)
from tender.schema import Category, NodeDetail, Position, RejectedPosition

__all__ = ["export_result_xlsx"]

# Листы книги результата.
SHEET_MAT = "Мат"
SHEET_CHECK = "Проверка"
SHEET_REJECTED = "Отброшено"
SHEET_NODES = "Состав узлов"
SHEET_WORKS = "Работы и демонтаж"
SHEET_LEFT = "Не разобрано"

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

_LEFT_HEADERS: tuple[str, ...] = ("Что это", "Строка документа", "Почему не разобрана", "Где")

# Группы листа «Мат»: категория и подпись строки-заголовка группы.
_GROUPS: tuple[tuple[Category | None, str], ...] = (
    (Category.EQUIPMENT, "ОБОРУДОВАНИЕ 1"),
    (None, "МАТЕРИАЛ"),
)

_TOTAL_LABEL = "ИТОГО"

# Вид строки на листе «Работы и демонтаж».
_WORK_KIND = "работа"
_MACHINE_KIND = "машина"
_DEMOUNT_KIND = "демонтаж"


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
            sheet.cell(row=row, column=3, value=name_with_mark(position))
            sheet.cell(row=row, column=4, value=unit_or_dash(position))
            sheet.cell(row=row, column=5, value=position.quantity)
            sheet.cell(row=row, column=9, value=note_text(position) or None)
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
        if not needs_check(position):
            continue
        source = first_source(position)
        sheet.cell(row=row, column=1, value=name_with_mark(position))
        sheet.cell(row=row, column=2, value=unit_or_dash(position))
        sheet.cell(row=row, column=3, value=position.quantity)
        sheet.cell(row=row, column=4, value="; ".join(check_reasons(position)))
        sheet.cell(row=row, column=5, value=quantity_variants(position) or None)
        sheet.cell(row=row, column=6, value=source.file if source else None)
        sheet.cell(row=row, column=7, value=sheet_page(source) or None)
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
        source = first_source(position)
        sheet.cell(row=row, column=1, value=name_with_mark(position))
        sheet.cell(row=row, column=2, value=position.quantity)
        sheet.cell(row=row, column=3, value=unit_or_dash(position))
        sheet.cell(row=row, column=4, value=item.reason)
        sheet.cell(row=row, column=5, value=source_place(source) or None)
        row += 1


def _write_nodes_sheet(book: openpyxl.Workbook, details: list[NodeDetail]) -> None:
    """Лист «Состав узлов»: элемент состава и его количество на один узел."""
    sheet = book.create_sheet(SHEET_NODES)
    _write_headers(sheet, _NODES_HEADERS)

    row = 2
    for detail in details:
        position = detail.position
        source = first_source(position)
        sheet.cell(row=row, column=1, value=detail.node)
        sheet.cell(row=row, column=2, value=detail.count)
        sheet.cell(row=row, column=3, value=name_with_mark(position))
        sheet.cell(row=row, column=4, value=position.quantity)
        sheet.cell(row=row, column=5, value=unit_or_dash(position))
        sheet.cell(row=row, column=6, value=source_place(source) or None)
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
        sheet.cell(row=row, column=3, value=work.unit or NO_UNIT)
        sheet.cell(row=row, column=4, value=work.quantity)
        sheet.cell(row=row, column=5, value=work.file or None)
        sheet.cell(row=row, column=6, value=work.sheet or None)
        sheet.cell(row=row, column=7, value=None)
        sheet.cell(row=row, column=8, value=work.row)
        sheet.cell(row=row, column=9, value=work.section or None)
        row += 1

    for machine in machines:
        sheet.cell(row=row, column=1, value=_MACHINE_KIND)
        sheet.cell(row=row, column=2, value=name_with_mark(machine))
        sheet.cell(row=row, column=3, value=NO_UNIT)
        sheet.cell(row=row, column=4, value=machine.quantity)
        sheet.cell(row=row, column=5, value=machine.file or None)
        sheet.cell(row=row, column=6, value=None)
        sheet.cell(row=row, column=7, value=machine.table)
        sheet.cell(row=row, column=8, value=machine.row)
        sheet.cell(row=row, column=9, value=machine.purpose or None)
        row += 1

    for position in dismantled:
        source = first_source(position)
        sheet.cell(row=row, column=1, value=_DEMOUNT_KIND)
        sheet.cell(row=row, column=2, value=name_with_mark(position))
        sheet.cell(row=row, column=3, value=unit_or_dash(position))
        sheet.cell(row=row, column=4, value=position.quantity)
        sheet.cell(row=row, column=5, value=source.file if source else None)
        sheet.cell(row=row, column=6, value=sheet_page(source) or None)
        sheet.cell(row=row, column=7, value=source.table if source else None)
        sheet.cell(row=row, column=8, value=source.row if source else None)
        sheet.cell(row=row, column=9, value=note_text(position) or None)
        row += 1


def _write_left_sheet(book: openpyxl.Workbook, left: LeftView) -> None:
    """Лист «Не разобрано»: сначала то, что проверить, затем листы, номера и остальное."""
    sheet = book.create_sheet(SHEET_LEFT)
    _write_headers(sheet, _LEFT_HEADERS)

    def write_items(kind: str, items: list[LeftItem]) -> None:
        for item in items:
            sheet.append([kind, plain_text(item.row.text), item.row.reason, "; ".join(item.places)])

    write_items("проверить", left.check)
    for table in left.sheets:
        sheet.append(["непрочитанная таблица", plain_text(table.title) or None, table.reason, table.place])
    for gap in left.gaps:
        sheet.append(["пропуск в нумерации", f"нет № {', '.join(gap.missing)}", None, gap_place(gap)])
    write_items("прочитано в другом месте", left.known)
    write_items("похоже, не поставка", left.other)


def export_result_xlsx(
    positions: list[Position],
    rejected: list[RejectedPosition],
    details: list[NodeDetail],
    works: list[WorkItem],
    machines: list[MachineItem],
    dismantled: list[Position],
    path: str | Path,
    left: LeftView | None = None,
) -> Path:
    """Записать результат сверки в книгу ``result.xlsx`` и вернуть её путь.

    Лист «Мат» повторяет форму исходного сметного листа, остальные листы —
    рабочие: спорные позиции, отброшенные позиции, состав узлов и работы.
    Лист «Не разобрано» есть, только когда учёт строк для тендера сделан.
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
        if left is not None:
            _write_left_sheet(book, left)
        book.save(target)
    finally:
        book.close()

    return target
