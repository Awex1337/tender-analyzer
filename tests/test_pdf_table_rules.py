"""Синтетические проверки разбора таблиц на линиях: полоса заголовка, ширина, дубли линий и роли."""

from __future__ import annotations

from tender.pdf.layout import PageLayout, Rule, Word
from tender.pdf.table import find_tables

# Координаты синтетических листов: заголовок сверху, таблица под ним.
_TOP = 50.0
_BOTTOM = 60.0
_WIDTH = 600.0
_HEIGHT = 800.0


def word(text: str, x0: float, x1: float, top: float = _TOP, bottom: float = _BOTTOM) -> Word:
    """Слово листа с заданными границами по x и по вертикали."""
    return Word(text=text, x0=x0, x1=x1, top=top, bottom=bottom, size=10.0)


def h_rule(top: float, x0: float = 40.0, x1: float = 560.0) -> Rule:
    """Горизонтальная линия на высоте ``top``."""
    return Rule(x0=x0, x1=x1, top=top, bottom=top)


def v_rule(x: float, top: float = 30.0, bottom: float = 650.0) -> Rule:
    """Вертикальная линия на ``x`` от ``top`` до ``bottom``.

    ``top`` по умолчанию равен верху полосы заголовка (30): линия обязана
    пересекать полосу заголовка целиком, иначе она колонками не считается.
    """
    return Rule(x0=x, x1=x, top=top, bottom=bottom)


def layout(
    words: list[Word],
    h_rules: list[Rule] | None = None,
    v_rules: list[Rule] | None = None,
) -> PageLayout:
    """Разметка листа из готовых слов и линий."""
    return PageLayout(
        number=1,
        width=_WIDTH,
        height=_HEIGHT,
        words=words,
        h_rules=h_rules or [],
        v_rules=v_rules or [],
    )


def test_short_rule_in_neighbour_column_does_not_cut_header() -> None:
    """Короткий отрезок линии в соседней колонке не обрезает заголовок: многострочные ячейки собраны."""
    words = [
        # Все слова заголовка — в одной полосе 30..80: строки многострочных ячеек
        # не уходят ниже ``bottom`` слов первой строки, иначе колонки по линиям
        # теряют их при разборе заголовка.
        # Все слова заголовка — в одной полосе 30..80: строки многострочных ячеек
        # не уходят ниже ``bottom`` слов первой строки, иначе колонки по линиям
        # теряют их при разборе заголовка.
        word("Наименование", 50.0, 250.0, top=34.0, bottom=44.0),
        word("Масса", 50.0, 100.0, top=46.0, bottom=56.0),
        word("единицы,", 105.0, 175.0, top=58.0, bottom=68.0),
        word("кг", 180.0, 195.0, top=58.0, bottom=68.0),
        word("Количество", 340.0, 420.0, top=34.0, bottom=44.0),
        word("Единица", 470.0, 520.0, top=34.0, bottom=44.0),
        word("измерения", 470.0, 540.0, top=46.0, bottom=56.0),
        word("Кабель", 50.0, 110.0, top=100.0, bottom=110.0),
        word("100", 340.0, 360.0, top=100.0, bottom=110.0),
        word("кг", 470.0, 485.0, top=100.0, bottom=110.0),
    ]
    sheet = layout(
        words,
        h_rules=[
            # Полоса заголовка 30..80: в неё попадают все строки многострочных ячеек.
            h_rule(30.0),
            h_rule(80.0),
            h_rule(130.0),
            # Короткий отрезок в соседней колонке на высоте заголовка: полосой не служит.
            h_rule(52.0, x0=460.0, x1=550.0),
        ],
        v_rules=[
            v_rule(40.0),
            v_rule(260.0),
            v_rule(330.0),
            v_rule(460.0),
            v_rule(560.0),
        ],
    )

    tables = find_tables(sheet)

    assert len(tables) == 1
    table = tables[0]
    assert table.roles == {"name": 0, "qty": 1, "unit": 2}
    assert table.header == ["Наименование Масса единицы, кг", "Количество", "Единица измерения"]
    assert table.rows == [["Кабель", "100", "кг"]]


def test_label_left_of_table_is_not_in_header() -> None:
    """Подпись «М1:500» слева от таблицы не входит в заголовок и не расширяет таблицу."""
    words = [
        word("М1:500", 10.0, 35.0),
        word("Наименование", 50.0, 250.0, top=44.0, bottom=54.0),
        word("Количество", 340.0, 420.0, top=44.0, bottom=54.0),
        # «Ед.» и «изм.» — в одной колонке по линиям: центр каждого слова в
        # промежутке 460..560, иначе слово «Ед.» теряется при разборе заголовка.
        word("Ед.", 470.0, 490.0, top=44.0, bottom=54.0),
        word("изм.", 492.0, 520.0, top=56.0, bottom=66.0),
        word("Болт", 50.0, 120.0, top=100.0, bottom=110.0),
        word("10", 340.0, 355.0, top=100.0, bottom=110.0),
        word("шт", 470.0, 485.0, top=100.0, bottom=110.0),
    ]
    sheet = layout(
        words,
        h_rules=[h_rule(40.0), h_rule(70.0), h_rule(130.0)],
        # Линия слева от таблицы: по ширине заголовка она в таблицу не берётся.
        v_rules=[
            v_rule(5.0),
            v_rule(40.0),
            v_rule(260.0),
            v_rule(330.0),
            v_rule(460.0),
            v_rule(560.0),
        ],
    )

    tables = find_tables(sheet)

    assert len(tables) == 1
    table = tables[0]
    assert table.header == ["Наименование", "Количество", "Ед. изм."]
    assert table.rows == [["Болт", "10", "шт"]]
    # Область таблицы ограничена линиями заголовка: подпись слева в неё не попала.
    assert table.rows[0][0] == "Болт"
    assert table.area[0] >= 40.0


def test_double_vertical_lines_give_one_column_per_header_cell() -> None:
    """Двойные рамки с зазором 5 пунктов не дают лишних колонок."""
    words = [
        word("Наименование", 50.0, 250.0, top=44.0, bottom=54.0),
        word("Количество", 340.0, 420.0, top=44.0, bottom=54.0),
        # «Ед.» и «изм.» — в одной колонке по линиям: центр каждого слова в
        # промежутке 460..560, иначе слово «Ед.» теряется при разборе заголовка.
        word("Ед.", 470.0, 490.0, top=44.0, bottom=54.0),
        word("изм.", 492.0, 520.0, top=56.0, bottom=66.0),
        word("Гайка", 50.0, 100.0, top=100.0, bottom=110.0),
        word("4", 340.0, 350.0, top=100.0, bottom=110.0),
        word("шт", 470.0, 485.0, top=100.0, bottom=110.0),
    ]
    sheet = layout(
        words,
        h_rules=[h_rule(40.0), h_rule(70.0), h_rule(130.0)],
        v_rules=[
            v_rule(40.0),
            v_rule(45.0),
            v_rule(260.0),
            v_rule(265.0),
            v_rule(330.0),
            v_rule(335.0),
            v_rule(460.0),
            v_rule(465.0),
            v_rule(560.0),
        ],
    )

    tables = find_tables(sheet)

    assert len(tables) == 1
    table = tables[0]
    assert len(table.header) == 3
    assert table.roles == {"name": 0, "qty": 1, "unit": 2}
    assert table.rows == [["Гайка", "4", "шт"]]
    # Двойные рамки слиты: колонок ровно столько, сколько ячеек заголовка.
    assert len(table.columns) == 3


def test_empty_header_column_does_not_shift_roles() -> None:
    """Пустая колонка заголовка выбрасывается вместе с границей: число попадает в «qty»."""
    words = [
        word("Наименование", 50.0, 250.0, top=44.0, bottom=54.0),
        word("Количество", 340.0, 420.0, top=44.0, bottom=54.0),
        # «Ед.» и «изм.» — в одной колонке по линиям: центр каждого слова в
        # промежутке 460..560, иначе слово «Ед.» теряется при разборе заголовка.
        word("Ед.", 470.0, 490.0, top=44.0, bottom=54.0),
        word("изм.", 492.0, 520.0, top=56.0, bottom=66.0),
        word("Болт", 50.0, 120.0, top=100.0, bottom=110.0),
        word("10", 340.0, 355.0, top=100.0, bottom=110.0),
        word("шт", 470.0, 485.0, top=100.0, bottom=110.0),
    ]
    sheet = layout(
        words,
        h_rules=[h_rule(40.0), h_rule(70.0), h_rule(130.0)],
        # Линия на 300 даёт колонку без слов заголовка: она пустая и выбрасывается.
        v_rules=[
            v_rule(40.0),
            v_rule(260.0),
            v_rule(300.0),
            v_rule(330.0),
            v_rule(460.0),
            v_rule(560.0),
        ],
    )

    tables = find_tables(sheet)

    assert len(tables) == 1
    table = tables[0]
    assert table.header == ["Наименование", "Количество", "Ед. изм."]
    assert table.roles == {"name": 0, "qty": 1, "unit": 2}
    assert table.rows == [["Болт", "10", "шт"]]
    # Пустая колонка удалена вместе с границей: число «10» осталось в колонке «qty».
    assert table.rows[0][table.roles["qty"]] == "10"


def test_fully_ruled_table_is_marked_ruled() -> None:
    """Полностью олинзованная таблица разбирается как ``ruled``."""
    words = [
        word("Наименование", 50.0, 250.0, top=44.0, bottom=54.0),
        word("Количество", 340.0, 420.0, top=44.0, bottom=54.0),
        # «Ед.» и «изм.» — в одной колонке по линиям: центр каждого слова в
        # промежутке 460..560, иначе слово «Ед.» теряется при разборе заголовка.
        word("Ед.", 470.0, 490.0, top=44.0, bottom=54.0),
        word("изм.", 492.0, 520.0, top=56.0, bottom=66.0),
        word("Кабель", 50.0, 110.0, top=100.0, bottom=110.0),
        word("100", 340.0, 360.0, top=100.0, bottom=110.0),
        word("м", 470.0, 480.0, top=100.0, bottom=110.0),
        word("Гайка", 50.0, 100.0, top=140.0, bottom=150.0),
        word("4", 340.0, 350.0, top=140.0, bottom=150.0),
        word("шт", 470.0, 485.0, top=140.0, bottom=150.0),
    ]
    sheet = layout(
        words,
        h_rules=[h_rule(40.0), h_rule(70.0), h_rule(130.0), h_rule(170.0)],
        v_rules=[
            v_rule(40.0),
            v_rule(260.0),
            v_rule(330.0),
            v_rule(460.0),
            v_rule(560.0),
        ],
    )

    tables = find_tables(sheet)

    assert len(tables) == 1
    table = tables[0]
    assert table.ruled is True
    assert table.rows == [["Кабель", "100", "м"], ["Гайка", "4", "шт"]]
    assert table.header == ["Наименование", "Количество", "Ед. изм."]
