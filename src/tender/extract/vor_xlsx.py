"""Разбор ведомости объёмов работ (ВОР) из книги Excel.

Модуль работает только на ``openpyxl`` и регулярных выражениях: LLM здесь не
используется. Строка заголовков ищется по ключевым словам «наименование работ»
и «формула расчета», после чего строки листа делятся на разделы, работы и
формулы объёмов, которые разбираются :func:`tender.extract.vor_formula.parse_formula`.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

import openpyxl

from tender.extract.base import ExtractResult, HardCell, WorkItem, job_unit, snippet
from tender.extract.left_rows import LOST_ROW, UNREAD_TABLE, distinct_cells, left_row
from tender.extract.vor_formula import parse_formula
from tender.ingest.inventory import DocumentRecord
from tender.normalize import norm_text
from tender.pdf.quantity_rows import is_quantity_row
from tender.schema import Position, SourceRef
from tender.sites import names_site

if TYPE_CHECKING:  # pragma: no cover - только для подсказок типов
    from tender.llm.client import LLMClient

__all__ = ["extract"]

# Ключевые слова строки заголовков ВОР.
_NAME_KEYWORD = "наименование работ"
_FORMULA_KEYWORD = "формула расчета"
_UNIT_KEYWORD = "ед"
_QTY_KEYWORD = "кол"

# Строка, состоящая только из цифр и пробелов (нумерация колонок «1 2 3 4 5 6»).
_ONLY_DIGITS_RE = re.compile(r"[\d\s]+")

# Confidence позиций, вычитанных из формулы расчёта объёмов.
_FORMULA_CONFIDENCE = 0.9


def _header_variants(value: object) -> list[str]:
    """Нормализованный текст заголовочной ячейки и вариант с пробелами вместо точек."""
    text = norm_text(str(value))
    loose = norm_text(text.replace(".", " ").replace("-", " "))
    return [text, loose]


def _find_header(ws: openpyxl.worksheet.worksheet.Worksheet) -> tuple[int, dict[str, int]] | None:
    """Номер строки заголовков и карту ``name``/``unit``/``qty``/``formula`` -> колонка.

    Заголовочной считается первая строка, в которой одна ячейка содержит
    «наименование работ», а другая — «формула расчета».
    """
    for row in ws.iter_rows():
        name_col: int | None = None
        formula_col: int | None = None
        unit_col: int | None = None
        qty_col: int | None = None

        for cell in row:
            if cell.value is None:
                continue
            variants = _header_variants(cell.value)
            if name_col is None and any(_NAME_KEYWORD in text for text in variants):
                name_col = cell.column
            elif formula_col is None and any(
                _FORMULA_KEYWORD in text for text in variants
            ):
                formula_col = cell.column
            elif unit_col is None and any(
                text.startswith(_UNIT_KEYWORD) for text in variants
            ):
                unit_col = cell.column
            elif qty_col is None and any(_QTY_KEYWORD in text for text in variants):
                qty_col = cell.column

        if name_col is not None and formula_col is not None:
            columns = {"name": name_col, "formula": formula_col}
            if unit_col is not None:
                columns["unit"] = unit_col
            if qty_col is not None:
                columns["qty"] = qty_col
            return row[0].row, columns
    return None


def _cell_text(row: tuple[openpyxl.cell.Cell, ...], column: int | None) -> str:
    """Значение ячейки строки ``row`` в колонке ``column``; пустая ячейка даёт ``''``."""
    if column is None or column > len(row):
        return ""
    value = row[column - 1].value
    return "" if value is None else str(value).strip()


def _is_numbering_row(texts: list[str]) -> bool:
    """Строка нумерации колонок: каждая непустая ячейка — только цифры."""
    return all(_ONLY_DIGITS_RE.fullmatch(text) for text in texts)


def _to_float(text: str) -> float | None:
    """Число из текста ячейки количества или ``None``, если текст не числовой."""
    cleaned = text.replace("\xa0", "").replace(" ", "").replace(",", ".")
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def _keep_left(
    result: ExtractResult, doc: DocumentRecord, sheet: str, row: int, cells: list[str], reason: str
) -> None:
    """Записать в «Не разобрано» строку с единицей и количеством, которую разбор пропустил."""
    cells = distinct_cells(cells)
    if is_quantity_row(cells):
        result.leftovers.rows.append(
            left_row(cells, reason, sheet, file=doc.path, sheet=sheet, row=row)
        )


def extract(
    doc: DocumentRecord, path: Path, llm: LLMClient | None = None
) -> ExtractResult:
    """Разобрать ведомость объёмов работ из книги ``path``.

    Args:
        doc: Запись описи документа (берётся путь файла и имя листа).
        path: Путь к книге ``.xlsx`` или ``.xlsm``.
        llm: Клиент LLM; в этом разборе не используется.

    Returns:
        :class:`~tender.extract.base.ExtractResult` с позициями, работами,
        «трудными» ячейками и предупреждениями.
    """
    result = ExtractResult()
    workbook = openpyxl.load_workbook(path, data_only=True, read_only=False)
    try:
        for ws in workbook.worksheets:
            _read_sheet(ws, doc, result)
    finally:
        workbook.close()
    return result


def _read_sheet(
    ws: openpyxl.worksheet.worksheet.Worksheet,
    doc: DocumentRecord,
    result: ExtractResult,
) -> None:
    """Разобрать один лист книги и дописать найденное в ``result``."""
    header = _find_header(ws)
    if header is None:
        result.warnings.append(f"лист «{ws.title}»: не найдена строка заголовков ВОР")
        for row in ws.iter_rows():
            cells = ["" if cell.value is None else str(cell.value) for cell in row]
            _keep_left(result, doc, ws.title, row[0].row, cells, UNREAD_TABLE)
        return

    header_row, columns = header
    name_col = columns["name"]
    unit_col = columns.get("unit")
    qty_col = columns.get("qty")
    formula_col = columns["formula"]

    section: str | None = None
    site: str | None = None
    for row in ws.iter_rows(min_row=header_row + 1):
        texts = [
            "" if cell.value is None else str(cell.value).strip() for cell in row
        ]
        row_number = row[0].row
        if not any(texts):
            continue
        if _is_numbering_row([text for text in texts if text]):
            continue

        name = _cell_text(row, name_col)
        qty_text = _cell_text(row, qty_col)
        formula = _cell_text(row, formula_col)

        # Строка раздела: заполнена ровно одна ячейка и в ней нет количества.
        filled = [text for text in texts if text]
        if len(filled) == 1 and not _to_float(qty_text):
            section = filled[0]
            if names_site(section):
                site = section
            continue

        if not name or not (qty_text or formula):
            _keep_left(result, doc, ws.title, row_number, texts, LOST_ROW)
            continue

        unit_text = _cell_text(row, unit_col)
        work = WorkItem(
            name=name,
            unit=job_unit(unit_text),
            quantity=_to_float(qty_text),
            file=doc.path,
            sheet=ws.title,
            section=section,
            site=site,
            row=row_number,
        )

        if not formula:
            result.works.append(work)
            continue

        parsed = parse_formula(formula)
        for item in parsed.items:
            result.positions.append(
                Position(
                    name=item.name,
                    unit=item.unit,
                    quantity=item.quantity,
                    note=item.note,
                    category=None,
                    group=ws.title,
                    section=section,
                    site=site,
                    sources=[
                        SourceRef(
                            file=doc.path,
                            sheet=ws.title,
                            row=row_number,
                            snippet=snippet(formula),
                        )
                    ],
                    confidence=_FORMULA_CONFIDENCE,
                )
            )
            work.materials_ref.append(len(result.positions) - 1)

        if not parsed.items and not _ONLY_DIGITS_RE.fullmatch(formula):
            result.hard_cells.append(
                HardCell(
                    cell_id=f"{ws.title}!R{row_number}",
                    text=formula,
                    file=doc.path,
                    sheet=ws.title,
                    section=section,
                    site=site,
                    work_name=name,
                    row=row_number,
                )
            )
        elif parsed.items and parsed.leftovers:
            result.hard_cells.append(
                HardCell(
                    cell_id=f"{ws.title}!R{row_number}",
                    text="; ".join(parsed.leftovers),
                    file=doc.path,
                    sheet=ws.title,
                    section=section,
                    site=site,
                    work_name=name,
                    row=row_number,
                )
            )

        result.works.append(work)
