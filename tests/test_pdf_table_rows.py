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


def _fragmented_grid(gap: float = 0.0, second: str = "2", mark: str = "Ф-9") -> PageLayout:
    """Две позиции и общий заголовок, границы нарисованы частями."""
    xs = [40, 90, 260, 360, 440, 560]
    headers = ["Поз.", "Наименование", "Тип", "Ед. изм.", "Кол-во"]
    words = [word(text, x + 5, x + 42) for x, text in zip(xs, headers)]
    words.append(word("Оснастка", 110, 180, 75, 85))
    for y, values in [(105, ["1", "Валик", "В-8", "шт", "3"]),
                      (135, [second, "Фреза", mark, "шт", "7"])]:
        words.extend(
            word(value, x + 5, x + 42, y, y + 10)
            for x, value in zip(xs, values) if value
        )
    return layout(
        words,
        h_rules=[
            h_rule(40), h_rule(70), h_rule(95, 40, 360), h_rule(95.2, 360, 560),
            h_rule(125, 40, 260), h_rule(125, 260 + gap, 360), h_rule(125, 360, 560),
            h_rule(155),
        ],
        v_rules=[v_rule(x, 40, 155 if x in (xs[0], xs[-1]) else 70) for x in xs] + [v_rule(x, 95, 155) for x in xs[1:-1]],
    )


def test_fragmented_grid_recovers_numbered_items_and_heading() -> None:
    sheet = _fragmented_grid()
    assert find_tables(sheet)[0].mixed_qty == [0]
    table = find_tables(sheet, recover=True)[0]
    assert table.rows == [
        ["", "Оснастка", "", "", ""],
        ["1", "Валик", "В-8", "шт", "3"],
        ["2", "Фреза", "Ф-9", "шт", "7"],
    ]
    assert not table.mixed_qty
    assert len(table.row_gaps) == len(table.rows)


def test_fragmented_grid_keeps_ambiguous_band() -> None:
    for sheet in (_fragmented_grid(gap=8), _fragmented_grid(second="1"), _fragmented_grid(mark="")):
        table = find_tables(sheet, recover=True)[0]
        assert table.mixed_qty == [0]
        assert table.rows[0][4] == "3 / 7"
