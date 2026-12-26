"""Выгрузка полного перечня в Excel."""

from __future__ import annotations

from io import BytesIO

import openpyxl

from tender.export.full_xlsx import FULL_COLUMNS, full_xlsx
from tender.full_list import FullRow, State
from tender.schema import Position, SourceRef


def _sheet(rows: list[FullRow]) -> openpyxl.worksheet.worksheet.Worksheet:
    return openpyxl.load_workbook(BytesIO(full_xlsx(rows))).active


def test_every_row_with_reason_and_place() -> None:
    """Строки все и по порядку; в шапке отбор; объекта нет, если он один."""
    source = SourceRef(file="папка/а.pdf", page=2, table=1, row=3)
    sheet = _sheet(
        [
            FullRow(Position(name="Насос", unit="шт", quantity=2, sources=[source]), State.LISTED),
            FullRow(Position(name="Итого", sources=[source]), State.DROPPED, "Итоговая строка"),
        ]
    )
    head, first, second = sheet.values
    assert head == tuple(name for name in FULL_COLUMNS if name != "Объект")
    assert first[:5] == (1, "Насос", "шт", 2, "В перечне")
    assert second[4:7] == ("Отсеяна", "Итоговая строка", "а.pdf")
    assert "стр. 2" in second[7]
    assert sheet.auto_filter.ref == "A1:H3" and sheet.freeze_panes == "A2"


def test_site_and_odd_text() -> None:
    """Объект есть, когда их несколько; формула и служебные знаки не ломают книгу."""
    sheet = _sheet([FullRow(Position(name="=1+1\x02", site="Полевая 1"), State.UNREAD)])
    head, row = sheet.values
    assert row[head.index("Объект")] == "Полевая 1"
    assert row[1] == "'=1+1"
    assert sheet["B2"].data_type == "s"
