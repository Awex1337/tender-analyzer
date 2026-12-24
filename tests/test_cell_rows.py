"""Объединённые ячейки: линия между позициями короче таблицы (придуманные листы)."""

from __future__ import annotations

from tender.pdf.cell_rows import inner_tops, is_banner, split_by_tops
from tender.pdf.layout import PageLayout, Rule, Word
from tender.pdf.table import RawTable, find_tables

# Графы «Поз. | Наименование | Тип | Ед. изм. | Кол. | Примечание».
_X = [50.0, 80.0, 250.0, 350.0, 400.0, 450.0, 550.0]
_COLUMNS = list(zip(_X, _X[1:]))
_TOP, _HEAD, _BOTTOM = 100.0, 120.0, 220.0


def _word(text: str, column: int, top: float) -> Word:
    left = _X[column] + 4
    return Word(text=text, x0=left, x1=left + min(5.0 * len(text), _X[column + 1] - left - 4), top=top, bottom=top + 10)


def _line(top: float, first: int = 0, last: int = 6) -> Rule:
    return Rule(x0=_X[first], x1=_X[last], top=top, bottom=top)


def _table(words: list[Word], rules: list[Rule]) -> RawTable:
    titles = ("Поз.", "Наименование", "Тип", "Ед. изм.", "Кол.", "Примечание")
    layout = PageLayout(
        number=1,
        width=600.0,
        height=800.0,
        words=[*(_word(text, index, 105.0) for index, text in enumerate(titles)), *words],
        h_rules=[_line(_TOP), _line(_HEAD), _line(_BOTTOM), *rules],
        v_rules=[Rule(x0=x, x1=x, top=_TOP, bottom=_BOTTOM) for x in _X],
    )
    tables = find_tables(layout)
    assert len(tables) == 1
    return tables[0]


def _marks(top_first: float, top_second: float) -> list[Word]:
    """Две позиции, марка каждой в две строки: по тексту их начало не видно."""
    words = []
    for number, (top, mark, size, qty) in enumerate(
        ((top_first, "ААА-нг", "7х1", "15"), (top_second, "БББ-нг", "9х2", "40")), start=1
    ):
        words += [
            _word(str(number), 0, top + 6), _word(mark, 2, top), _word(size, 2, top + 12),
            _word("м", 3, top + 6), _word(qty, 4, top + 6),
        ]
    return words


def test_common_name_is_repeated_for_each_mark() -> None:
    """Название в объединённой ячейке относится ко всем маркам, количества не слипаются."""
    words = [_word("Шнур", 1, 150.0), _word("учебный", 1, 162.0), *_marks(130.0, 180.0)]
    table = _table(words, [_line(170.0, 0, 1), _line(170.0, 2, 6)])

    assert [row[1:5] for row in table.rows] == [
        ["Шнур учебный", "ААА-нг 7х1", "м", "15"],
        ["Шнур учебный", "БББ-нг 9х2", "м", "40"],
    ]
    assert table.mixed_qty == []


def test_common_note_is_repeated_and_names_are_cut_by_line() -> None:
    """Объединено примечание: названия разных позиций не склеиваются."""
    words = [_word("Рейка", 1, 136.0), _word("Скоба", 1, 186.0), *_marks(130.0, 180.0), _word("для стенда", 5, 165.0)]
    table = _table(words, [_line(170.0, 0, 5)])

    assert [(row[1], row[4], row[5]) for row in table.rows] == [
        ("Рейка", "15", "для стенда"),
        ("Скоба", "40", "для стенда"),
    ]


def test_line_outside_quantity_column_is_not_a_border() -> None:
    """Линия, которая графу количества не пересекает, строку не делит."""
    rules = [_line(170.0, 1, 3)]
    assert inner_tops(rules, _COLUMNS, 4, 120.0, 220.0) == []


def test_line_from_short_pieces_is_a_border() -> None:
    """Граница, нарисованная отрезками по графам, — одна линия."""
    rules = [_line(170.0, index, index + 1) for index in (0, 2, 3, 4)]
    assert inner_tops(rules, _COLUMNS, 4, 120.0, 220.0) == [(170.0, frozenset({0, 2, 3, 4}))]


def test_row_with_only_common_cells_is_skipped() -> None:
    """Пустая строка рядом с объединённой ячейкой позицией не становится."""
    columns = [[], [_word("Шнур", 1, 165.0)], [_word("ААА", 2, 130.0)], [], [_word("5", 4, 130.0)], []]
    rows = split_by_tops(columns, [(170.0, frozenset({0, 2, 3, 4, 5}))])
    assert [[word.text for cell in row for word in cell] for row in rows] == [["Шнур", "ААА", "5"]]


def _grid_table(skip: tuple[int, ...]) -> RawTable:
    """Таблица, где в средней строке вертикальных линий с номерами ``skip`` нет."""
    titles = ("Поз.", "Наименование", "Тип", "Ед. изм.", "Кол.", "Примечание")
    heading = [Word(text=text, x0=x, x1=x + 55, top=145, bottom=155) for text, x in
               (("Устройства", 90), ("учебного", 235), ("стенда", 330), ("№3", 405))]
    rules = [Rule(x0=x, x1=x, top=100, bottom=180) for x in (_X[0], _X[-1])]
    rules += [Rule(x0=x, x1=x, top=top, bottom=bottom)
              for index, x in enumerate(_X[1:-1], start=1) for top, bottom in ((100, 140), (140, 160), (160, 180))
              if not (index in skip and top == 140)]
    items = [_word("1", 0, 125), _word("Рейка", 1, 125), _word("А-1", 2, 125), _word("шт", 3, 125), _word("4", 4, 125),
             _word("2", 0, 165), _word("Скоба", 1, 165), _word("Б-2", 2, 165), _word("шт", 3, 165), _word("6", 4, 165)]
    layout = PageLayout(
        number=1, width=600.0, height=800.0,
        words=[*(_word(text, index, 105.0) for index, text in enumerate(titles)), *heading, *items],
        h_rules=[_line(top) for top in (100.0, 120.0, 140.0, 160.0, 180.0)], v_rules=rules,
    )
    return find_tables(layout)[0]


def test_heading_across_the_table_is_not_cut() -> None:
    """Заголовок во всю ширину остаётся одной строкой в графе названия."""
    rows = _grid_table(skip=(2, 3, 4, 5)).rows
    assert rows[1] == ["", "Устройства учебного стенда №3", "", "", "", ""]
    assert [rows[0][1], rows[2][1]] == ["Рейка", "Скоба"]


def test_row_with_borders_is_not_a_heading() -> None:
    """Границы граф нарисованы — это обычная строка."""
    assert _grid_table(skip=()).rows[1][2] != ""


def test_borderless_table_has_no_headings() -> None:
    """В шапке границ нет — их отсутствие в строке ничего не значит."""
    assert is_banner(frozenset({-1, 0, 5}), frozenset(range(-1, 6)), 1, 4)
    assert not is_banner(frozenset({-1, 0, 2, 5}), frozenset(range(-1, 6)), 1, 4)
    assert not is_banner(frozenset(), frozenset(), 1, 4)


def test_header_text_touching_its_line_keeps_first_row() -> None:
    """Текст шапки вплотную к нижней линии: первая строка таблицы не пропадает."""
    titles = ("Поз.", "Наименование", "Тип", "Ед. изм.", "Кол.", "Примечание")
    rows = [(125.0, "Рейка", "15"), (155.0, "Скоба", "40")]
    layout = PageLayout(
        number=1,
        width=600.0,
        height=800.0,
        words=[
            *(_word(text, index, _HEAD - 10.4) for index, text in enumerate(titles)),
            *(_word(text, column, top) for top, name, qty in rows for column, text in ((1, name), (3, "шт"), (4, qty))),
        ],
        h_rules=[_line(top) for top in (_TOP, _HEAD, 150.0, 180.0)],
        v_rules=[Rule(x0=x, x1=x, top=_TOP, bottom=180.0) for x in _X],
    )
    table, = find_tables(layout)
    assert [(row[1], row[4]) for row in table.rows] == [("Рейка", "15"), ("Скоба", "40")]
