"""Синтетические проверки шапки и ширины таблицы по линиям, двойных линий и штампа (фаза 4.1)."""

from __future__ import annotations

import pytest

from tender.pdf.layout import PageLayout, Rule, Word
from tender.pdf.table import find_tables

_WIDTH = 840.0
_HEIGHT = 600.0


def word(text: str, x0: float, x1: float, top: float, bottom: float | None = None) -> Word:
    """Слово листа; высота строки 10 pt, если ``bottom`` не задан."""
    return Word(text=text, x0=x0, x1=x1, top=top, bottom=top + 10.0 if bottom is None else bottom)


def h_rule(top: float, x0: float, x1: float) -> Rule:
    """Горизонтальная линия на высоте ``top`` от ``x0`` до ``x1``."""
    return Rule(x0=x0, x1=x1, top=top, bottom=top)


def v_rule(x: float, top: float, bottom: float) -> Rule:
    """Вертикальная линия на ``x`` от ``top`` до ``bottom``."""
    return Rule(x0=x, x1=x, top=top, bottom=bottom)


def sheet(
    words: list[Word],
    h_rules: list[Rule],
    v_rules: list[Rule],
    stamp_words: list[Word] | None = None,
    stamp_top: float | None = None,
) -> PageLayout:
    """Разметка листа из готовых слов и линий."""
    return PageLayout(
        number=1,
        width=_WIDTH,
        height=_HEIGHT,
        words=words,
        h_rules=h_rules,
        v_rules=v_rules,
        stamp_words=stamp_words or [],
        stamp_top=stamp_top,
    )


# Таблица: графы «Поз. | Наименование | Единица измерения | Кол. | Масса единицы, кг».
# Края граф по x; шапка от 100 до 130 (две строки), строки данных по 20 pt ниже.
_X = [100.0, 130.0, 330.0, 400.0, 440.0, 500.0]
_HEAD_TOP, _HEAD_BOTTOM = 100.0, 130.0
_TABLE_BOTTOM = 190.0


def header_words(unit_spelling: tuple[str, str] = ("Единица", "измерения")) -> list[Word]:
    """Двухстрочная шапка; «Наименование» и «Кол.» — в первой строке."""
    first, second = unit_spelling
    return [
        word("Поз.", 103.0, 125.0, 103.0),
        word("Наименование", 180.0, 280.0, 103.0),
        word(first, 335.0, 395.0, 103.0),
        word(second, 335.0, 395.0, 116.0),
        word("Кол.", 405.0, 435.0, 103.0),
        word("Масса", 445.0, 495.0, 103.0),
        word("единицы, кг", 445.0, 495.0, 116.0),
    ]


def data_words() -> list[Word]:
    """Две строки данных; у первой многострочное наименование."""
    return [
        word("1", 105.0, 110.0, 135.0),
        word("Лоток кабельный", 135.0, 260.0, 135.0),
        word("200х50", 135.0, 190.0, 148.0),
        word("шт", 340.0, 355.0, 135.0),
        word("12", 410.0, 425.0, 135.0),
        word("3,4", 450.0, 470.0, 135.0),
        word("2", 105.0, 110.0, 165.0),
        word("Крышка лотка", 135.0, 240.0, 165.0),
        word("шт", 340.0, 355.0, 165.0),
        word("6", 410.0, 420.0, 165.0),
        word("1,1", 450.0, 470.0, 165.0),
    ]


def table_rules(double_gap: float | None = None) -> tuple[list[Rule], list[Rule]]:
    """Линии таблицы: рамка, линия под шапкой, строки; ``double_gap`` — двойные границы граф."""
    left, right = _X[0], _X[-1]
    h_rules = [
        h_rule(_HEAD_TOP - 3.0, left, right),
        h_rule(_HEAD_BOTTOM, left, right),
        h_rule(160.0, left, right),
        h_rule(_TABLE_BOTTOM, left, right),
    ]
    v_rules = [v_rule(x, _HEAD_TOP - 3.0, _TABLE_BOTTOM) for x in _X]
    if double_gap is not None:
        v_rules += [v_rule(x + double_gap, _HEAD_TOP - 3.0, _TABLE_BOTTOM) for x in _X[1:-1]]
    return h_rules, v_rules


def roles_and_row(table) -> tuple[dict[str, int], list[str]]:
    """Роли таблицы и первая строка данных."""
    return table.roles, table.rows[0]


@pytest.mark.parametrize(
    "unit_spelling",
    [("Единица", "измерения"), ("Ед.", "изм."), ("Ед.изм.", "")],
)
def test_short_segment_in_neighbour_column_does_not_cut_header(
    unit_spelling: tuple[str, str],
) -> None:
    """Короткий отрезок в графе «Масса» на высоте шапки не обрезает шапку до одной строки."""
    h_rules, v_rules = table_rules()
    # Отрезок делит графу «Масса» между строками шапки, но под «Наименованием» не проходит:
    # раньше он становился нижней границей шапки, и вторая строка заголовков терялась.
    h_rules.append(h_rule(114.5, _X[4], _X[5]))
    words = [w for w in header_words(unit_spelling) if w.text] + data_words()

    tables = find_tables(sheet(words, h_rules, v_rules))

    assert len(tables) == 1
    table = tables[0]
    assert {"name", "qty"} <= set(table.roles)
    assert table.ruled is True
    unit_text = " ".join(part for part in unit_spelling if part)
    assert unit_text in table.header
    assert "Масса единицы, кг" in table.header
    row = table.rows[0]
    assert row[table.roles["name"]] == "Лоток кабельный 200х50"
    assert row[table.roles["qty"]] == "12"


def test_drawing_label_left_of_table_does_not_widen_it() -> None:
    """Надпись «М1:500» и вертикальные линии чертежа левее таблицы не расширяют её."""
    h_rules, v_rules = table_rules()
    # Чертёж левее таблицы: своя вертикаль через полосу шапки и надпись масштаба между
    # ней и рамкой таблицы — раньше надпись считалась графой шапки.
    v_rules += [v_rule(40.0, 20.0, 400.0), v_rule(70.0, 60.0, 300.0)]
    words = header_words() + data_words() + [word("М1:500", 75.0, 95.0, 110.0)]

    tables = find_tables(sheet(words, h_rules, v_rules))

    assert len(tables) == 1
    table = tables[0]
    assert all("М1:500" not in cell for cell in table.header)
    assert len(table.header) == len(_X) - 1
    assert table.rows[0][table.roles["qty"]] == "12"


@pytest.mark.parametrize("gap", [3.0, 5.0, 7.0])
def test_double_rules_make_one_border(gap: float) -> None:
    """Двойные границы граф (зазор меньше 8 pt) не дают ложных узких столбцов."""
    h_rules, v_rules = table_rules(double_gap=gap)

    tables = find_tables(sheet(header_words() + data_words(), h_rules, v_rules))

    assert len(tables) == 1
    table = tables[0]
    assert len(table.header) == len(_X) - 1
    assert all(len(row) == len(table.header) for row in table.rows)
    assert table.rows[1][table.roles["qty"]] == "6"


def test_empty_header_cell_does_not_shift_roles() -> None:
    """Пустая графа шапки выбрасывается вместе с границей: количество попадает в «Кол.»."""
    h_rules, v_rules = table_rules()
    # Графа единиц без заголовка (бывает на листах, где единица одна на всю таблицу):
    # раньше заголовки сдвигались на графу влево, и «Кол.» указывала на единицы.
    words = [w for w in header_words() if w.x0 != 335.0] + data_words()

    tables = find_tables(sheet(words, h_rules, v_rules))

    assert len(tables) == 1
    table = tables[0]
    assert table.header[table.roles["name"]] == "Наименование"
    assert table.header[table.roles["qty"]] == "Кол."
    assert table.rows[0][table.roles["qty"]] == "12"
    assert table.rows[0][table.roles["name"]] == "Лоток кабельный 200х50"


def test_stamp_right_of_table_does_not_cut_rows() -> None:
    """Штамп правее таблицы: строки ниже верха штампа остаются в таблице."""
    h_rules, v_rules = table_rules()
    stamp = [word("Изм.", 600.0, 620.0, 150.0), word("Лист", 640.0, 660.0, 150.0)]

    tables = find_tables(
        sheet(header_words() + data_words(), h_rules, v_rules, stamp_words=stamp, stamp_top=150.0)
    )

    assert len(tables) == 1
    assert len(tables[0].rows) == 2


def test_stamp_under_table_still_cuts() -> None:
    """Штамп под таблицей (пересекает её по x) по-прежнему обрезает область."""
    h_rules, v_rules = table_rules()
    stamp = [word("Изм.", 120.0, 140.0, 150.0), word("Лист", 200.0, 220.0, 150.0)]

    tables = find_tables(
        sheet(header_words() + data_words(), h_rules, v_rules, stamp_words=stamp, stamp_top=150.0)
    )

    assert len(tables) == 1
    assert len(tables[0].rows) == 1
