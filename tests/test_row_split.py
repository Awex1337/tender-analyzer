"""Несколько количеств в одной строке таблицы PDF: разделение на позиции и пометка."""

from __future__ import annotations

from pathlib import Path

import pdfplumber
import pytest
from reportlab.pdfgen import canvas

from pdf_helpers import draw_table, make_pdf_cyr
from tender.extract.pdf_spec import TableContext, TableResult, table_positions
from tender.pdf.clean import layout_from_pdf_page
from tender.pdf.row_split import has_quantity
from tender.pdf.table import RawTable, find_tables

_HEADER = ["Поз.", "Наименование", "Обозначение", "Кол.", "Ед. изм.", "Примечание"]
_WIDTHS = [35.0, 170.0, 110.0, 55.0, 55.0, 100.0]
_LAST = ["9", "Лоток", "ЛП", "7", "шт", ""]


def _table(tmp_path: Path, row: list[str], shift: float = 0.0) -> RawTable:
    """Таблица на линиях: проверяемая строка и обычная строка под ней.

    ``shift`` опускает числа ячейки количества относительно остальных колонок.
    """

    def draw(c: canvas.Canvas, font: str) -> None:
        cells = [*row[:3], "" if shift else row[3], *row[4:]]
        height = 14.0 * max(cell.count("\n") + 1 for cell in row) + shift
        draw_table(
            c, font, 30, 780, _WIDTHS, [_HEADER, cells, _LAST], row_heights=[14.0, height, 14.0]
        )
        if shift:
            for number, part in enumerate(row[3].split("\n")):
                c.drawString(30 + sum(_WIDTHS[:3]) + 2, 780 - 14 - 10 - number * 14 - shift, part)

    path = make_pdf_cyr(tmp_path / "s.pdf", [draw])
    with pdfplumber.open(path) as pdf:
        tables = find_tables(layout_from_pdf_page(pdf.pages[0], 1))
    assert len(tables) == 1
    return tables[0]


def _parse(tmp_path: Path, row: list[str], shift: float = 0.0) -> TableResult:
    """Позиции таблицы без последней обычной строки."""
    result = table_positions(
        _table(tmp_path, row, shift), TableContext(doc_path="s.pdf", page=1, table_no=1)
    )
    assert (result.positions[-1].name, result.positions[-1].quantity) == ("Лоток", 7.0)
    result.positions.pop()
    return result


def _short(result: TableResult) -> list[tuple[str, str | None, float | None, str | None]]:
    """Наименование, марка, количество и единица каждой позиции."""
    return [(p.name, p.mark, p.quantity, p.unit) for p in result.positions]


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        pytest.param(
            ["1", "Кабель силовой", "Марка-А\n2х2,5\nМарка-Б\n3х2,5", "30\n\n100", "м\n\nм", ""],
            [
                ("Кабель силовой", "Марка-А 2х2,5", 30.0, "м"),
                ("Кабель силовой", "Марка-Б 3х2,5", 100.0, "м"),
            ],
            id="общее наименование, разные марки",
        ),
        pytest.param(
            ["", "Автомат А1\nАвтомат А2\nАвтомат А3", "", "1\n2\n3", "шт\nшт\nшт", ""],
            [("Автомат А1", None, 1.0, "шт"), ("Автомат А2", None, 2.0, "шт"), ("Автомат А3", None, 3.0, "шт")],
            id="три строки подряд",
        ),
        pytest.param(
            ["", "Провод А\nПровод Б", "", "1 200 м\n2,5 м", "", ""],
            [("Провод А", None, 1200.0, "м"), ("Провод Б", None, 2.5, "м")],
            id="единица в ячейке количества",
        ),
        pytest.param(
            ["1\n2", "Болт М8\nто же, М10", "", "4\n100", "", ""],
            [("Болт М8", None, 4.0, None), ("то же, М10", None, 100.0, None)],
            id="номера позиций, единицы нет",
        ),
        pytest.param(
            ["", "Щит учета\nнавесной\nКоробка", "", "2\n\n15", "шт.\n\nм", ""],
            [("Щит учета навесной", None, 2.0, "шт"), ("Коробка", None, 15.0, "м")],
            id="перенос наименования и разные единицы",
        ),
    ],
)
def test_row_is_split(
    tmp_path: Path, row: list[str], expected: list[tuple[str, str | None, float, str | None]]
) -> None:
    """Если видно, сколько позиций в строке, каждая получает своё количество."""
    result = _parse(tmp_path, row)

    assert _short(result) == expected
    assert all(not position.flags for position in result.positions)
    assert result.warnings == []


@pytest.mark.parametrize(
    ("row", "note", "unit"),
    [
        pytest.param(["1", "Кабель силовой", "Марка-А", "30\n100", "м\nм", ""], "30 / 100", "м", id="марка одна"),
        pytest.param(["1", "Кабель А\nКабель Б", "", "30\n100", "м", ""], "30 / 100", "м", id="единица одна"),
        pytest.param(
            ["1", "Кабель силовой\nс медными жилами", "", "30\n100", "м\nм", ""],
            "30 / 100", "м", id="вторая строка — продолжение",
        ),
        pytest.param(
            ["1", "Кабель\nГОСТ 1-2000", "", "30\n100", "м\nм", ""], "30 / 100", "м", id="вторая строка — ГОСТ"
        ),
        pytest.param(
            ["1", "Кабель силовой", "Марка-А\n3х2,5", "30\n100", "м\nм", ""],
            "30 / 100", "м", id="вторая строка — размер",
        ),
        pytest.param(["1", "Шкаф", "", "1\n\n200", "", "в запас"], "1 / 200; в запас", None, id="без единиц"),
        pytest.param(
            ["1", "Реле А\nРеле Б\nРеле В", "", "1\n1\n1", "шт\nм\nкг\nт", ""], "1 / 1 / 1; шт м кг т", None, id="единиц больше"
        ),
    ],
)
def test_unclear_row_has_no_quantity(tmp_path: Path, row: list[str], note: str, unit: str | None) -> None:
    """Если позиции не разделить, количество пустое, числа — в примечании, строка помечена."""
    result = _parse(tmp_path, row)

    assert len(result.positions) == 1
    position = result.positions[0]
    assert position.quantity is None
    assert position.flags == ["qty_mixed"]
    assert position.note == note
    assert position.unit == unit
    assert result.warnings == [
        "s.pdf: стр. 1, таблица 1, строка 1 — несколько количеств, не удалось разнести по позициям"
    ]


def test_numbers_between_text_lines_are_not_split(tmp_path: Path) -> None:
    """Числа стоят между строками текста: чьи они, непонятно."""
    result = _parse(tmp_path, ["1", "Кабель А\nКабель Б", "", "30\n100", "м\nм", ""], shift=7.0)

    assert [(p.quantity, p.flags) for p in result.positions] == [(None, ["qty_mixed"])]


@pytest.mark.parametrize(
    ("row", "quantity", "unit"),
    [
        pytest.param(["1", "Кабель", "", "1 200", "м", ""], 1200.0, "м", id="разряды через пробел"),
        pytest.param(["1", "Кабель\nсиловой", "", "12 500,5", "м", ""], 12500.5, "м", id="наименование в две строки"),
        pytest.param(["1", "Кабель", "", "30\nм", "", ""], 30.0, "м", id="единица под числом"),
        pytest.param(["1", "Кабель", "", "", "м", ""], None, "м", id="количества нет"),
    ],
)
def test_single_quantity_is_unchanged(
    tmp_path: Path, row: list[str], quantity: float | None, unit: str
) -> None:
    """Одно количество в ячейке читается как раньше."""
    result = _parse(tmp_path, row)

    assert [(p.quantity, p.unit, p.flags) for p in result.positions] == [(quantity, unit, [])]


def test_raised_index_is_not_a_quantity(tmp_path: Path) -> None:
    """Поднятая мелкая «3» в «м³» — не второе количество."""

    def draw(c: canvas.Canvas, font: str) -> None:
        draw_table(c, font, 30, 780, _WIDTHS, [_HEADER, ["1", "Бетон", "", "12 м", "", ""], _LAST], row_height=20)
        c.setFont(font, 4)
        c.drawString(30 + sum(_WIDTHS[:3]) + 25, 780 - 20 - 3.5, "3")

    path = make_pdf_cyr(tmp_path / "s.pdf", [draw])
    with pdfplumber.open(path) as pdf:
        table = find_tables(layout_from_pdf_page(pdf.pages[0], 1))[0]

    assert table.mixed_qty == []
    assert len(table.rows) == 2


def test_note_is_not_cut_in_the_middle(tmp_path: Path) -> None:
    """Примечание на две строки достаётся обеим позициям целиком."""
    row = ["", "Реле А\nРеле Б", "", "3\n4", "шт\nшт", "поставка\nзаказчика"]

    assert [p.note for p in _parse(tmp_path, row).positions] == ["поставка заказчика"] * 2


def test_word_break_does_not_join_quantities(tmp_path: Path) -> None:
    """Таблица без линий: при переносе слова два количества не сливаются в число."""

    def draw(c: canvas.Canvas, font: str) -> None:
        rows = [["Наименование", "Кол.", "Ед. изм."], ["Кабель-", "30", "м"], ["ный лоток", "100", "м"], ["Щит", "1", "шт"]]
        draw_table(c, font, 30, 780, [200, 80, 80], rows, lines=False)

    path = make_pdf_cyr(tmp_path / "s.pdf", [draw])
    with pdfplumber.open(path) as pdf:
        table = find_tables(layout_from_pdf_page(pdf.pages[0], 1))[0]

    assert table.rows[0] == ["Кабельный лоток", "30 / 100", "м м"]
    assert table.mixed_qty == [0]


@pytest.mark.parametrize("text", ["30", "1 200", "2,5", "30 м", "7 шт.", "4 компл.", "12 м3", "3 кв. м", "5*", "4 (запас)"])
def test_has_quantity(text: str) -> None:
    """Число, возможно с единицей, сноской или пояснением в скобках."""
    assert has_quantity(text)


@pytest.mark.parametrize("text", ["", "м", "3х2,5", "30-40", "ГОСТ 10", "2 провода марки А", "(в запас)", "по месту"])
def test_has_no_quantity(text: str) -> None:
    """Размеры, диапазоны и текст количеством не считаются."""
    assert not has_quantity(text)
