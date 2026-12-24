"""Синтетические проверки разбора строк таблиц: линии, колонки, переносы и подпись."""

from __future__ import annotations

from pathlib import Path

import pdfplumber
from reportlab.pdfgen import canvas

from pdf_helpers import draw_table, make_pdf_cyr, register_cyr_font
from tender.pdf.clean import layout_from_pdf_page
from tender.pdf.layout import PageLayout, Rule, Word
from tender.pdf.table import find_tables

# Координаты синтетических листов: заголовок сверху, таблица под ним, штамп внизу.
_TOP = 50.0
_BOTTOM = 60.0
_WIDTH = 600.0
_HEIGHT = 800.0
_STAMP_TOP = 700.0


def word(text: str, x0: float, x1: float, top: float = _TOP, bottom: float = _BOTTOM) -> Word:
    """Слово листа с заданными границами по x и по вертикали."""
    return Word(text=text, x0=x0, x1=x1, top=top, bottom=bottom, size=10.0)


def h_rule(top: float, x0: float = 40.0, x1: float = 560.0) -> Rule:
    """Горизонтальная линия на высоте ``top``."""
    return Rule(x0=x0, x1=x1, top=top, bottom=top)


def v_rule(x: float, top: float = _TOP, bottom: float = 650.0) -> Rule:
    """Вертикальная линия на ``x`` от ``top`` до ``bottom``."""
    return Rule(x0=x, x1=x, top=top, bottom=bottom)


def layout(
    words: list[Word],
    h_rules: list[Rule] | None = None,
    v_rules: list[Rule] | None = None,
    stamp_top: float | None = None,
) -> PageLayout:
    """Разметка листа из готовых слов и линий."""
    return PageLayout(
        number=1,
        width=_WIDTH,
        height=_HEIGHT,
        words=words,
        h_rules=h_rules or [],
        v_rules=v_rules or [],
        stamp_top=stamp_top,
    )


def ruled_header() -> list[Word]:
    """Заголовок «Наименование | Ед. изм. | Кол-во» на линиях."""
    return [
        word("Наименование", 50.0, 250.0),
        word("Ед.", 270.0, 290.0),
        word("изм.", 292.0, 320.0),
        word("Кол-во", 340.0, 390.0),
    ]


def ruled_layout(
    words: list[Word],
    h_rules: list[Rule],
    stamp_top: float | None = None,
) -> PageLayout:
    """Лист с таблицей на вертикальных линиях и заданными горизонтальными линиями."""
    return layout(
        ruled_header() + words,
        h_rules=h_rules,
        v_rules=[v_rule(40.0), v_rule(260.0), v_rule(330.0), v_rule(560.0)],
        stamp_top=stamp_top,
    )


def test_ruled_rows_with_multiline_cell() -> None:
    """Таблица на линиях: одна строка на полосу, многострочная ячейка склеена."""
    words = [
        word("Кабель", 50.0, 110.0, top=80.0, bottom=90.0),
        word("силовой", 50.0, 130.0, top=94.0, bottom=104.0),
        word("ВВГнг", 50.0, 100.0, top=108.0, bottom=118.0),
        word("шт", 270.0, 285.0, top=80.0, bottom=90.0),
        word("100", 340.0, 360.0, top=80.0, bottom=90.0),
        word("Гайка", 50.0, 100.0, top=140.0, bottom=150.0),
        word("шт", 270.0, 285.0, top=140.0, bottom=150.0),
        word("4", 340.0, 350.0, top=140.0, bottom=150.0),
    ]
    sheet = ruled_layout(
        words,
        h_rules=[h_rule(40.0), h_rule(70.0), h_rule(130.0), h_rule(170.0)],
    )

    tables = find_tables(sheet)

    assert len(tables) == 1
    table = tables[0]
    assert table.ruled is True
    assert table.rows == [
        ["Кабель силовой ВВГнг", "шт", "100"],
        ["Гайка", "шт", "4"],
    ]


def test_rows_without_rules() -> None:
    """Таблица без линий: строки по строкам слов, ``ruled`` False, разрывы заполнены."""
    words = [
        word("Болт", 50.0, 120.0, top=100.0, bottom=110.0),
        word("шт", 270.0, 285.0, top=100.0, bottom=110.0),
        word("10", 340.0, 355.0, top=100.0, bottom=110.0),
        word("Гайка", 50.0, 120.0, top=140.0, bottom=150.0),
        word("шт", 270.0, 285.0, top=140.0, bottom=150.0),
        word("4", 340.0, 350.0, top=140.0, bottom=150.0),
    ]
    sheet = layout(ruled_header() + words)

    tables = find_tables(sheet)

    assert len(tables) == 1
    table = tables[0]
    assert table.ruled is False
    assert table.rows == [
        ["Болт", "шт", "10"],
        ["Гайка", "шт", "4"],
    ]
    # Разрыв — от ``top`` строки до ``bottom`` предыдущей: 100 - 60 и 140 - 110.
    assert table.row_gaps == [40.0, 30.0]


def test_two_tables_side_by_side_rows_not_mixed() -> None:
    """Две таблицы рядом: строки каждой таблицы не смешиваются."""
    left = [
        word("Наименование", 50.0, 200.0),
        word("Кол-во", 210.0, 250.0),
        word("Болт", 50.0, 120.0, top=100.0, bottom=110.0),
        word("10", 210.0, 225.0, top=100.0, bottom=110.0),
        word("Гайка", 50.0, 120.0, top=140.0, bottom=150.0),
        word("4", 210.0, 220.0, top=140.0, bottom=150.0),
    ]
    right = [
        word("Наименование", 320.0, 470.0),
        word("Кол-во", 480.0, 530.0),
        word("Кабель", 320.0, 390.0, top=100.0, bottom=110.0),
        word("20", 480.0, 495.0, top=100.0, bottom=110.0),
        word("Лоток", 320.0, 380.0, top=140.0, bottom=150.0),
        word("6", 480.0, 490.0, top=140.0, bottom=150.0),
    ]

    tables = find_tables(layout(left + right))

    assert len(tables) == 2
    # Области таблиц не пересекаются: строки каждой берутся только из своей половины.
    assert tables[0].rows == [["Болт", "10"], ["Гайка", "4"]]
    assert tables[1].rows == [["Кабель", "20"], ["Лоток", "6"]]
    assert tables[0].caption == ""
    assert tables[1].caption == ""


def test_hyphen_split_word_is_glued() -> None:
    """Перенос внутри ячейки склеен: «кабель-» + «ный» даёт «кабельный»."""
    words = [
        word("кабель-", 50.0, 120.0, top=100.0, bottom=110.0),
        word("ный", 50.0, 90.0, top=114.0, bottom=124.0),
        word("шт", 270.0, 285.0, top=100.0, bottom=110.0),
        word("5", 340.0, 350.0, top=100.0, bottom=110.0),
    ]
    sheet = layout(ruled_header() + words)

    tables = find_tables(sheet)

    assert len(tables) == 1
    assert tables[0].rows == [["кабельный", "шт", "5"]]


def test_table_above_stamp_is_not_cut() -> None:
    """Таблица вплотную к штампу разбирается целиком."""
    words = [
        word("Болт", 50.0, 120.0, top=100.0, bottom=110.0),
        word("шт", 270.0, 285.0, top=100.0, bottom=110.0),
        word("10", 340.0, 355.0, top=100.0, bottom=110.0),
        word("Гайка", 50.0, 120.0, top=140.0, bottom=150.0),
        word("шт", 270.0, 285.0, top=140.0, bottom=150.0),
        word("4", 340.0, 350.0, top=140.0, bottom=150.0),
    ]
    sheet = layout(ruled_header() + words, stamp_top=_STAMP_TOP)

    tables = find_tables(sheet)

    assert len(tables) == 1
    assert tables[0].rows == [["Болт", "шт", "10"], ["Гайка", "шт", "4"]]
    assert len(tables[0].row_gaps) == len(tables[0].rows)


def test_caption_above_header() -> None:
    """Подпись над заголовком найдена и слова чужой таблицы в неё не попали."""
    words = [
        word("Спецификация", 50.0, 160.0, top=10.0, bottom=20.0),
        word("демонтируемого", 165.0, 290.0, top=10.0, bottom=20.0),
        word("оборудования", 295.0, 400.0, top=10.0, bottom=20.0),
    ] + ruled_header() + [
        word("Болт", 50.0, 120.0, top=100.0, bottom=110.0),
        word("шт", 270.0, 285.0, top=100.0, bottom=110.0),
        word("10", 340.0, 355.0, top=100.0, bottom=110.0),
    ]

    tables = find_tables(layout(words))

    assert len(tables) == 1
    assert tables[0].caption == "Спецификация демонтируемого оборудования"


def test_find_tables_from_pdf(tmp_path: Path) -> None:
    """Сквозная проверка: строки таблицы читаются из настоящего PDF."""
    register_cyr_font()

    def draw(c: canvas.Canvas, font: str) -> None:
        c.setFont(font, 12)
        c.drawString(50, 760, "Спецификация демонтируемого оборудования")
        draw_table(
            c,
            font,
            50,
            700,
            [150.0, 60.0, 60.0],
            [
                ["Наименование", "Ед. изм.", "Кол-во"],
                ["Кабель", "шт", "10"],
                ["Гайка", "шт", "4"],
            ],
        )

    path = make_pdf_cyr(tmp_path / "rows.pdf", [draw])

    with pdfplumber.open(path) as pdf:
        sheet = layout_from_pdf_page(pdf.pages[0], 1, needs_encoding_fix=False)

    tables = find_tables(sheet)

    assert len(tables) == 1
    table = tables[0]
    assert table.page == 1
    assert table.header == ["Наименование", "Ед. изм.", "Кол-во"]
    assert table.roles == {"name": 0, "unit": 1, "qty": 2}
    assert table.rows == [["Кабель", "шт", "10"], ["Гайка", "шт", "4"]]
    assert table.caption == "Спецификация демонтируемого оборудования"


def test_stacked_tables_with_shared_lines_are_read_once() -> None:
    """Верхняя таблица кончается у шапки нижней: её строки во второй раз не читаются."""

    def table(top: float, *rows: tuple[str, str, str]) -> list[Word]:
        lines = [("Наименование", "Ед. изм.", "Кол-во"), *rows]
        return [
            word(text, x0, x0 + 45.0, top + 20.0 * number, top + 20.0 * number + 10.0)
            for number, line in enumerate(lines)
            for x0, text in zip((50.0, 270.0, 340.0), line, strict=True)
        ]

    sheet = layout(
        table(50.0, ("Болт", "шт", "10"), ("Шайба", "шт", "20"))
        + table(110.0, ("Гайка", "шт", "4"), ("Винт", "шт", "6")),
        h_rules=[h_rule(top) for top in (45.0, 65.0, 85.0, 105.0, 125.0, 145.0, 165.0)],
        v_rules=[v_rule(x, 45.0, 165.0) for x in (40.0, 260.0, 330.0, 560.0)],
    )

    upper, lower = find_tables(sheet)

    assert upper.rows == [["Болт", "шт", "10"], ["Шайба", "шт", "20"]]
    assert lower.rows == [["Гайка", "шт", "4"], ["Винт", "шт", "6"]]


def test_stacked_tables_without_lines_are_read_once() -> None:
    """То же без линий: таблицы стоят вплотную, разрыва между ними нет."""

    def row(top: float, name: str, qty: str) -> list[Word]:
        return [word(name, 50.0, 150.0, top, top + 10.0), word(qty, 210.0, 250.0, top, top + 10.0)]

    sheet = layout(
        row(50.0, "Наименование", "Кол-во")
        + row(75.0, "Болт", "10")
        + row(110.0, "Наименование", "Кол-во")
        + row(135.0, "Гайка", "4")
    )

    upper, lower = find_tables(sheet)

    assert upper.rows == [["Болт", "10"]]
    assert lower.rows == [["Гайка", "4"]]
