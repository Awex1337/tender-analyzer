"""Экспорт сводного результата сверки в книгу ``result.xlsx``.

Лист «Мат» — подробный перечень, его можно загрузить обратно через
:func:`tender.gold.load_gold`. «Укрупнённый» — те же строки, но состав изделий свёрнут. Рядом
листы «Работы» и «Машины» и рабочие листы: «Проверка» (спорные позиции),
«Отброшено», «Состав узлов» и «Не разобрано». Из какого файла строка, пишется
только на рабочих листах: в самом перечне этого нет намеренно.
"""

from __future__ import annotations

from pathlib import Path

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.properties import PageSetupProperties
from openpyxl.worksheet.worksheet import Worksheet

from tender.gold import RESULT_HEADERS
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
from tender.tree import build_tree

__all__ = ["export_result_xlsx"]

# Листы книги результата.
SHEET_MAT = "Мат"
SHEET_TREE = "Укрупнённый"
SHEET_CHECK = "Проверка"
SHEET_REJECTED = "Отброшено"
SHEET_NODES = "Состав узлов"
SHEET_WORKS = "Работы"
SHEET_MACHINES = "Машины"
SHEET_LEFT = "Не разобрано"

# Столбцы листов: заголовок и ширина в знаках. Высоту строк Excel подбирает по тексту сам.
# Лист «Мат» своей книги загрузчик узнаёт по заголовкам, поэтому они заданы у него.
_MAT_COLUMNS: dict[str, int] = dict(zip(RESULT_HEADERS, (6, 70, 11, 15, 13, 45), strict=True))
_TREE_COLUMNS: dict[str, int] = {
    "№": 6,
    "Наименование": 70,
    "Единица": 11,
    "Количество": 15,
    "Входит строк": 13,
    "Примечание": 45,
}
_CHECK_COLUMNS: dict[str, int] = {
    "Наименование": 55,
    "Единица": 11,
    "Количество": 15,
    "Что проверить": 32,
    "Количества в документах": 38,
    "Файл": 38,
    "Лист / страница": 18,
    "Таблица": 11,
    "Строка": 9,
    "Текст источника": 60,
}
_REJECTED_COLUMNS: dict[str, int] = {
    "Наименование": 60,
    "Количество": 15,
    "Единица": 11,
    "Причина": 38,
    "Источник": 50,
}
_NODES_COLUMNS: dict[str, int] = {
    "Узел": 40,
    "Число узлов": 13,
    "Элемент": 60,
    "Количество на узел": 15,
    "Единица": 11,
    "Источник": 50,
}
_WORKS_COLUMNS: dict[str, int] = {
    "Вид": 34,
    "Наименование": 70,
    "Единица": 11,
    "Количество": 15,
    "Раздел": 36,
    "Примечание": 34,
    "Что проверить": 32,
}
_MACHINES_COLUMNS: dict[str, int] = {
    "Наименование": 55,
    "Марка": 28,
    "Количество": 15,
    "Для чего": 50,
    "Что проверить": 32,
}
_LEFT_COLUMNS: dict[str, int] = {
    "Что это": 26,
    "Строка документа": 80,
    "Почему не разобрана": 38,
    "Где": 50,
}

# Оформление: шапка и заголовки групп полужирные на сером, у всех ячеек тонкая рамка.
_BOLD = Font(name="Calibri", size=11, bold=True)
_FILL = PatternFill("solid", fgColor="E7E6E6")
_LINE = Side(style="thin", color="BFBFBF")
_BORDER = Border(left=_LINE, right=_LINE, top=_LINE, bottom=_LINE)
_HEADER_ALIGNMENT = Alignment(horizontal="center", vertical="center", wrap_text=True)
_TEXT_ALIGNMENT = Alignment(vertical="top", wrap_text=True)
_INSIDE_ALIGNMENT = Alignment(horizontal="left", vertical="top", wrap_text=True, indent=2)
_NUMBER_ALIGNMENT = Alignment(horizontal="center", vertical="top", wrap_text=True)

# Группы листа «Мат»: категория и подпись строки-заголовка группы.
_GROUPS: tuple[tuple[Category | None, str], ...] = (
    (Category.EQUIPMENT, "ОБОРУДОВАНИЕ 1"),
    (None, "МАТЕРИАЛ"),
)

_TOTAL_LABEL = "ИТОГО"


def _note(position: Position) -> str | None:
    """Примечание строки; первым стоит объект, если их в тендере несколько."""
    site = f"объект: {position.site}" if position.site else ""
    return "; ".join(filter(None, (site, note_text(position)))) or None


def _add_sheet(book: openpyxl.Workbook, title: str, columns: dict[str, int]) -> Worksheet:
    """Новый лист с заголовками ``columns`` в первой строке."""
    sheet = book.create_sheet(title)
    sheet.append(list(columns))
    return sheet


def _format_sheet(sheet: Worksheet, columns: dict[str, int]) -> None:
    """Ширина столбцов, перенос текста, рамки и шапка, которая видна при прокрутке."""
    for number, width in enumerate(columns.values(), start=1):
        sheet.column_dimensions[get_column_letter(number)].width = width
    for row in sheet.iter_rows(max_col=len(columns)):
        for cell in row:
            cell.alignment = _NUMBER_ALIGNMENT if cell.data_type == "n" else _TEXT_ALIGNMENT
            cell.border = _BORDER
    for cell in sheet[1]:
        cell.font = _BOLD
        cell.fill = _FILL
        cell.alignment = _HEADER_ALIGNMENT
    sheet.freeze_panes = "A2"
    # При печати таблица помещается по ширине листа, шапка повторяется на каждом.
    sheet.print_title_rows = "1:1"
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.paperSize = sheet.PAPERSIZE_A4
    sheet.page_setup.fitToHeight = 0
    sheet.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)


def _write_mat_sheet(book: openpyxl.Workbook, positions: list[Position]) -> None:
    """Лист «Мат»: группы оборудования и материалов с итогами по каждой группе."""
    sheet = _add_sheet(book, SHEET_MAT, _MAT_COLUMNS)
    titles: list[int] = []
    totals: list[int] = []
    for category, title in _GROUPS:
        # В материалы попадает всё остальное, включая позиции без категории,
        # чтобы ни одна позиция не пропала из выгрузки.
        equipment = category is Category.EQUIPMENT
        group = [p for p in positions if (p.category == Category.EQUIPMENT) is equipment]
        sheet.append([None, title])
        titles.append(sheet.max_row)
        for number, position in enumerate(group, start=1):
            sheet.append(
                [
                    number,
                    name_with_mark(position),
                    unit_or_dash(position),
                    position.quantity,
                    None,
                    _note(position),
                ]
            )
        sheet.append([None, _TOTAL_LABEL, None, sum(p.quantity or 0 for p in group)])
        totals.append(sheet.max_row)

    _format_sheet(sheet, _MAT_COLUMNS)
    for row in [*titles, *totals]:
        for cell in sheet[row]:
            cell.font = _BOLD
            if row in titles:
                cell.fill = _FILL


def _write_tree_sheet(book: openpyxl.Workbook, positions: list[Position]) -> None:
    """Лист «Укрупнённый»: части и размеры спрятаны под главной строкой, их открывает «+» слева."""
    sheet = _add_sheet(book, SHEET_TREE, _TREE_COLUMNS)
    titles: list[int] = []
    inside: list[int] = []
    for category, title in _GROUPS:
        equipment = category is Category.EQUIPMENT
        sheet.append([None, title])
        titles.append(sheet.max_row)
        number = 0
        for node in build_tree(positions):
            # Ветка целиком стоит в группе своей первой строки, иначе часть оторвалась бы от изделия.
            main = positions[node.rows[0]]
            if (main.category == Category.EQUIPMENT) is not equipment:
                continue
            number += 1
            parts = len(node.children) or None
            if node.head is None:
                sheet.append([number, plain_text(node.title), None, None, parts, None])
            else:
                sheet.append(
                    [number, name_with_mark(main), unit_or_dash(main), main.quantity, parts, _note(main)]
                )
            for index in node.children:
                part = positions[index]
                sheet.append([None, name_with_mark(part), unit_or_dash(part), part.quantity, None, _note(part)])
                inside.append(sheet.max_row)

    _format_sheet(sheet, _TREE_COLUMNS)
    for row in titles:
        for cell in sheet[row]:
            cell.font = _BOLD
            cell.fill = _FILL
    sheet.sheet_properties.outlinePr.summaryBelow = False
    for row in inside:
        sheet.row_dimensions[row].outlineLevel = 1
        sheet.row_dimensions[row].hidden = True
        sheet.cell(row, 2).alignment = _INSIDE_ALIGNMENT


def _write_check_sheet(book: openpyxl.Workbook, positions: list[Position]) -> None:
    """Лист «Проверка»: позиции, которые нужно сверить вручную."""
    sheet = _add_sheet(book, SHEET_CHECK, _CHECK_COLUMNS)
    for position in positions:
        if not needs_check(position):
            continue
        source = first_source(position)
        cells = [
            name_with_mark(position),
            unit_or_dash(position),
            position.quantity,
            "; ".join(check_reasons(position)),
            quantity_variants(position) or None,
        ]
        if source is not None:
            cells += [source.file, sheet_page(source) or None, source.table, source.row, source.snippet]
        sheet.append(cells)
    _format_sheet(sheet, _CHECK_COLUMNS)


def _write_rejected_sheet(book: openpyxl.Workbook, rejected: list[RejectedPosition]) -> None:
    """Лист «Отброшено»: позиции, снятые при сверке, с причиной снятия."""
    sheet = _add_sheet(book, SHEET_REJECTED, _REJECTED_COLUMNS)
    for item in rejected:
        position = item.position
        sheet.append(
            [
                name_with_mark(position),
                position.quantity,
                unit_or_dash(position),
                item.reason,
                source_place(first_source(position)) or None,
            ]
        )
    _format_sheet(sheet, _REJECTED_COLUMNS)


def _write_nodes_sheet(book: openpyxl.Workbook, details: list[NodeDetail]) -> None:
    """Лист «Состав узлов»: элемент состава и его количество на один узел."""
    sheet = _add_sheet(book, SHEET_NODES, _NODES_COLUMNS)
    for detail in details:
        position = detail.position
        sheet.append(
            [
                detail.node,
                detail.count,
                name_with_mark(position),
                position.quantity,
                unit_or_dash(position),
                source_place(first_source(position)) or None,
            ]
        )
    _format_sheet(sheet, _NODES_COLUMNS)


def _write_works_sheet(book: openpyxl.Workbook, works: list[Position]) -> None:
    """Лист «Работы»: одна строка на работу."""
    sheet = _add_sheet(book, SHEET_WORKS, _WORKS_COLUMNS)
    for work in works:
        sheet.append(
            [
                job_kind(work),
                plain_text(name_with_mark(work)),
                unit_or_dash(work),
                work.quantity,
                plain_text(work.section or "") or None,
                plain_text(_note(work) or "") or None,
                "; ".join(check_reasons(work)) or None,
            ]
        )
    _format_sheet(sheet, _WORKS_COLUMNS)


def _write_machines_sheet(book: openpyxl.Workbook, machines: list[Position]) -> None:
    """Лист «Машины»: одна строка на машину."""
    sheet = _add_sheet(book, SHEET_MACHINES, _MACHINES_COLUMNS)
    for machine in machines:
        sheet.append(
            [
                plain_text(machine.name),
                machine.mark,
                machine.quantity,
                plain_text(_note(machine) or "") or None,
                "; ".join(check_reasons(machine)) or None,
            ]
        )
    _format_sheet(sheet, _MACHINES_COLUMNS)


def _write_left_sheet(book: openpyxl.Workbook, left: LeftView) -> None:
    """Лист «Не разобрано»: сначала то, что проверить, затем листы, номера и остальное."""
    sheet = _add_sheet(book, SHEET_LEFT, _LEFT_COLUMNS)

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
    _format_sheet(sheet, _LEFT_COLUMNS)


def export_result_xlsx(
    positions: list[Position],
    rejected: list[RejectedPosition],
    details: list[NodeDetail],
    path: str | Path,
    left: LeftView | None = None,
) -> Path:
    """Записать результат сверки в книгу ``result.xlsx`` и вернуть её путь.

    Листы «Мат», «Укрупнённый», «Работы» и «Машины» — сам перечень, остальные рабочие: спорные
    позиции, отброшенные позиции и состав узлов.
    Лист «Не разобрано» есть, только когда учёт строк для тендера сделан.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)

    book = openpyxl.Workbook()
    book.remove(book.active)
    try:
        supply = [position for position in positions if is_supply(position)]
        _write_mat_sheet(book, supply)
        _write_tree_sheet(book, supply)
        _write_works_sheet(book, [p for p in positions if p.category is Category.WORK])
        _write_machines_sheet(book, [p for p in positions if p.category is Category.MACHINE])
        _write_check_sheet(book, supply)
        _write_rejected_sheet(book, rejected)
        _write_nodes_sheet(book, details)
        if left is not None:
            _write_left_sheet(book, left)
        book.save(target)
    finally:
        book.close()

    return target
