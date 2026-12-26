"""Полный перечень в Excel: все прочитанные строки документов и что с каждой стало."""

from __future__ import annotations

from io import BytesIO

import openpyxl
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.utils import get_column_letter

from tender.export.result_xlsx import _add_sheet, _format_sheet
from tender.full_list import FullRow
from tender.leftovers import plain_text
from tender.review import name_with_mark, site_text, source_files, unit_or_dash

__all__ = ["FULL_COLUMNS", "full_xlsx"]

_SHEET = "Полный перечень"
_SITE = "Объект"

#: Столбцы листа и их ширина в знаках.
FULL_COLUMNS: dict[str, int] = {
    "№": 7,
    "Наименование": 60,
    "Единица": 11,
    "Количество": 13,
    _SITE: 24,
    "Что со строкой": 18,
    "Почему": 50,
    "Файл": 34,
    "Место в документах": 60,
}


def _text(value: str) -> str | None:
    """Текст ячейки: без знаков, которые Excel не принимает, и не формула."""
    return plain_text(ILLEGAL_CHARACTERS_RE.sub(" ", value).strip()) or None


def full_xlsx(rows: list[FullRow]) -> bytes:
    """Книга с одним листом; в шапке стоит отбор, чтобы оставить, например, только отсеянные.

    Столбец «Объект» есть, только когда в тендере несколько объектов.
    """
    sites = any(row.position.site for row in rows)
    columns = {name: width for name, width in FULL_COLUMNS.items() if sites or name != _SITE}
    book = openpyxl.Workbook()
    book.remove(book.active)
    try:
        sheet = _add_sheet(book, _SHEET, columns)
        for number, row in enumerate(rows, start=1):
            position = row.position
            cells = {
                "№": number,
                "Наименование": _text(name_with_mark(position)),
                "Единица": _text(unit_or_dash(position)),
                "Количество": position.quantity,
                _SITE: _text(site_text(position)),
                "Что со строкой": row.state.value,
                "Почему": _text(row.reason),
                "Файл": _text(source_files(position)),
                "Место в документах": _text(row.place),
            }
            sheet.append([cells[name] for name in columns])
        _format_sheet(sheet, columns)
        sheet.auto_filter.ref = f"A1:{get_column_letter(len(columns))}{sheet.max_row}"
        stream = BytesIO()
        book.save(stream)
    finally:
        book.close()
    return stream.getvalue()
