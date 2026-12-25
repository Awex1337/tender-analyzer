"""Экспорт сводного результата сверки в книгу ``result.xlsx``.

Книга повторяет форму исходного сметного листа («Мат»), поэтому её можно
загрузить обратно через :func:`tender.gold.load_gold`, и добавляет рабочие
листы: «Проверка» (спорные позиции), «Работы», «Машины», «Отброшено»,
«Состав узлов» и «Не разобрано».
"""

from __future__ import annotations

from pathlib import Path

import openpyxl
from openpyxl.styles import Font

from tender.leftovers import LeftItem, LeftView, gap_place, plain_text
from tender.review import (
    check_reasons,
    first_source,
    job_kind,
    name_with_mark,
    needs_check,
    note_text,
    source_place,
    quantity_variants,
    sheet_page,
    unit_or_dash,
)
from tender.schema import Category, NodeDetail, Position, RejectedPosition, is_supply

__all__ = ["export_result_xlsx"]

# Листы книги результата.
SHEET_MAT = "Мат"
SHEET_CHECK = "Проверка"
SHEET_REJECTED = "Отброшено"
SHEET_NODES = "Состав узлов"
SHEET_WORKS = "Работы"
SHEET_MACHINES = "Машины"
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
_PLACE_HEADERS: tuple[str, ...] = ("Файл", "Лист / страница", "Таблица", "Строка")
_WORKS_HEADERS: tuple[str, ...] = (
    "Вид", "Наименование", "Единица", "Количество", "Раздел", "Примечание", "Что проверить", *_PLACE_HEADERS
)
_MACHINES_HEADERS: tuple[str, ...] = (
    "Наименование", "Марка", "Количество", "Для чего", "Что проверить", *_PLACE_HEADERS
)

_LEFT_HEADERS: tuple[str, ...] = ("Что это", "Строка документа", "Почему не разобрана", "Где")

# Группы листа «Мат»: категория и подпись строки-заголовка группы.
_GROUPS: tuple[tuple[Category | None, str], ...] = (
    (Category.EQUIPMENT, "ОБОРУДОВАНИЕ 1"),
    (None, "МАТЕРИАЛ"),
)

_TOTAL_LABEL = "ИТОГО"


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


def _write_jobs_sheet(
    book: openpyxl.Workbook, title: str, headers: tuple[str, ...], jobs: list[Position]
) -> None:
    """Лист работ или машин: одна строка на работу или машину и место в документе."""
    sheet = book.create_sheet(title)
    _write_headers(sheet, headers)
    for job in jobs:
        source = first_source(job)
        name = plain_text(job.name)
        check = "; ".join(check_reasons(job)) or None
        note = plain_text(note_text(job)) or None
        if job.category is Category.MACHINE:
            cells = [name, job.mark, job.quantity, note, check]
        else:
            section = plain_text(job.section or "") or None
            cells = [job_kind(job), plain_text(name_with_mark(job)), unit_or_dash(job), job.quantity, section, note, check]
        place = [source.file, sheet_page(source) or None, source.table, source.row] if source else []
        sheet.append([*cells, *place])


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
    path: str | Path,
    left: LeftView | None = None,
) -> Path:
    """Записать результат сверки в книгу ``result.xlsx`` и вернуть её путь.

    Лист «Мат» повторяет форму исходного сметного листа, остальные листы —
    рабочие: работы, машины, спорные позиции, отброшенные позиции и состав узлов.
    Лист «Не разобрано» есть, только когда учёт строк для тендера сделан.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)

    book = openpyxl.Workbook()
    book.remove(book.active)
    try:
        supply = [position for position in positions if is_supply(position)]
        _write_mat_sheet(book, supply)
        _write_jobs_sheet(
            book, SHEET_WORKS, _WORKS_HEADERS, [p for p in positions if p.category is Category.WORK]
        )
        _write_jobs_sheet(
            book, SHEET_MACHINES, _MACHINES_HEADERS, [p for p in positions if p.category is Category.MACHINE]
        )
        _write_check_sheet(book, supply)
        _write_rejected_sheet(book, rejected)
        _write_nodes_sheet(book, details)
        if left is not None:
            _write_left_sheet(book, left)
        book.save(target)
    finally:
        book.close()

    return target
