"""Вертикальная надпись чертежа не ломает таблицу, которая читается и без неё."""

from __future__ import annotations

from pathlib import Path

import pdfplumber
import pytest
from pdf_helpers import draw_table, make_pdf_cyr
from reportlab.lib.pagesizes import A3, landscape
from reportlab.pdfgen import canvas

from tender.pdf.clean import layout_from_pdf_page
from tender.pdf.spec_pages import is_spec_table
from tender.pdf.table import RawTable, find_tables

_WIDTHS = [40.0, 120.0, 200.0, 40.0, 50.0]
_HEADER = ["Поз.", "Обозначение", "Наименование", "Кол.", "Масса ед., кг"]
_ROWS = [["1", "ГОСТ 1-90", "Швеллер 20", "2", "18,4"], ["2", "ГОСТ 2-90", "Уголок 50", "4", "3,8"]]


@pytest.mark.parametrize("text", ["2500", "Ось А", "Кабель", "Масса", "Колонна К1", "Марка"])
@pytest.mark.parametrize("x", [130, 300, 385, 435])
def test_drawing_label_does_not_break_table(tmp_path: Path, text: str, x: int) -> None:
    """Все строки обычной таблицы остаются на месте, где бы ни стояла надпись."""

    def draw(c: canvas.Canvas, font: str) -> None:
        draw_table(c, font, 60, 700, _WIDTHS, [_HEADER, *_ROWS], row_heights=[60, 16, 16])
        c.saveState()
        c.translate(x, 645)
        c.rotate(90)
        c.drawString(0, 0, text)
        c.restoreState()

    path = make_pdf_cyr(tmp_path / "a.pdf", [draw], landscape(A3))
    with pdfplumber.open(path) as pdf:
        tables = find_tables(layout_from_pdf_page(pdf.pages[0], 1))

    assert len(tables) == 1
    name, qty = tables[0].roles["name"], tables[0].roles["qty"]
    assert [(row[name], row[qty]) for row in tables[0].rows] == [("Швеллер 20", "2"), ("Уголок 50", "4")]


@pytest.mark.parametrize(
    ("caption", "expected"),
    [
        ("Спецификация машин и механизмов", False),
        ("Спецификация строительных машин", False),
        ("Спецификация элементов машинного зала", True),
        ("Спецификация крепления механизма привода", True),
    ],
)
def test_specification_of_machines(caption: str, expected: bool) -> None:
    """Машины строителей — не поставка, а машинный зал и привод — место установки."""
    table = RawTable(
        page=1,
        header=_HEADER,
        roles={"pos": 0, "mark": 1, "name": 2, "qty": 3, "mass": 4},
        caption=caption,
        rows=_ROWS,
    )
    assert is_spec_table(table) is expected
