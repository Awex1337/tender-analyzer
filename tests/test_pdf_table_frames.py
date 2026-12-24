"""Синтетические проверки разбора таблиц: заголовки, колонки, роли и область."""

from __future__ import annotations

import pytest

from tender.pdf.layout import PageLayout, Rule, Word
from tender.pdf.table import RawTable, TableFrame, detect_frames, find_tables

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


def ruled_layout(stamp_top: float | None = None) -> PageLayout:
    """Лист с одной таблицей на вертикальных линиях."""
    return layout(
        ruled_header(),
        h_rules=[h_rule(40.0), h_rule(70.0)],
        v_rules=[v_rule(40.0), v_rule(260.0), v_rule(330.0), v_rule(560.0)],
        stamp_top=stamp_top,
    )


def test_ruled_table_roles() -> None:
    """Таблица на линиях: колонки по линиям, роли по заголовку."""
    frames = detect_frames(ruled_layout())

    assert len(frames) == 1
    frame = frames[0]
    assert frame.page == 1
    assert frame.header == ["Наименование", "Ед. изм.", "Кол-во"]
    assert frame.roles == {"name": 0, "unit": 1, "qty": 2}
    assert frame.columns == [(40.0, 260.0), (260.0, 330.0), (330.0, 560.0)]
    # Верх области — верх слов заголовка, низ — низ вертикальных линий.
    assert frame.area == (40.0, 560.0, _TOP, 650.0)


def test_header_without_rules() -> None:
    """Заголовок без линий: ячейки склеены по зазору, колонки по серединам."""
    words = [
        word("Наименование", 50.0, 250.0),
        word("Ед.", 270.0, 290.0),
        word("изм.", 292.0, 320.0),
        word("Кол-во", 340.0, 390.0),
        word("Болт", 50.0, 120.0, top=100.0, bottom=110.0),
        word("шт", 270.0, 285.0, top=100.0, bottom=110.0),
        word("10", 340.0, 355.0, top=100.0, bottom=110.0),
        word("Гайка", 50.0, 120.0, top=140.0, bottom=150.0),
        word("шт", 270.0, 285.0, top=140.0, bottom=150.0),
        word("4", 340.0, 350.0, top=140.0, bottom=150.0),
    ]

    frames = detect_frames(layout(words))

    assert len(frames) == 1
    frame = frames[0]
    assert frame.header == ["Наименование", "Ед. изм.", "Кол-во"]
    assert frame.roles == {"name": 0, "unit": 1, "qty": 2}
    assert frame.columns == [(10.0, 260.0), (260.0, 330.0), (330.0, 540.0)]
    # Верх области — верх слов заголовка, низ — низ последней строки текста.
    assert frame.area == (10.0, 540.0, _TOP, 150.0)


def test_hyphen_split_header() -> None:
    """Заголовок с переносом «Обозна-» / «чение» собирается в одну ячейку."""
    words = [
        word("Наименование", 50.0, 250.0),
        word("Обозна-", 270.0, 330.0),
        word("чение", 270.0, 320.0, top=62.0, bottom=72.0),
        word("Кол-во", 350.0, 400.0),
    ]

    frames = detect_frames(layout(words))

    assert len(frames) == 1
    frame = frames[0]
    assert frame.header == ["Наименование", "Обозначение", "Кол-во"]
    assert frame.roles == {"name": 0, "mark": 1, "qty": 2}


@pytest.mark.parametrize(
    ("cell", "role"),
    [
        ("Наименование", "name"),
        ("Кол.", "qty"),
        ("Кол-во", "qty"),
        ("Количество", "qty"),
        ("Ед. изм.", "unit"),
        ("Ед.изм", "unit"),
        ("Единица измерения", "unit"),
        ("Ед. изм.", "unit"),
        ("Обозначение", "mark"),
        ("Марка", "mark"),
        ("Тип", "mark"),
        ("Поз.", "pos"),
        ("Масса ед., кг", "mass"),
        ("Примечание", "note"),
        ("Поставщик", "supplier"),
        ("Изготовитель", "supplier"),
        ("Завод", "supplier"),
        ("Код", "code"),
    ],
)
def test_role_spellings(cell: str, role: str) -> None:
    """Каждое написание заголовка даёт свою роль."""
    words = [word("Наименование", 50.0, 250.0), word(cell, 270.0, 400.0), word("Кол-во", 420.0, 470.0)]

    frames = detect_frames(layout(words))

    assert len(frames) == 1
    assert frames[0].roles.get(role) is not None


@pytest.mark.parametrize(
    "cell",
    [
        "Единственный параметр изделия",
        "Единственная позиция перечня",
        "Типоразмер",
        "Типоразмер арматуры",
    ],
)
def test_long_headers_are_not_roles(cell: str) -> None:
    """Длинные заголовки с префиксом «ед» и «Типоразмер» ролей не получают."""
    words = [
        word("Наименование", 50.0, 250.0),
        word(cell, 270.0, 470.0),
        word("Кол-во", 490.0, 540.0),
    ]

    frames = detect_frames(layout(words))

    assert len(frames) == 1
    assert "unit" not in frames[0].roles
    assert "mark" not in frames[0].roles


def test_two_tables_side_by_side() -> None:
    """Две таблицы на листе дают две рамки с непересекающимися областями."""
    left = [
        word("Наименование", 50.0, 200.0),
        word("Кол-во", 210.0, 250.0),
        word("Болт", 50.0, 120.0, top=100.0, bottom=110.0),
        word("10", 210.0, 225.0, top=100.0, bottom=110.0),
    ]
    right = [
        word("Наименование", 320.0, 470.0),
        word("Кол-во", 480.0, 530.0),
        word("Гайка", 320.0, 390.0, top=100.0, bottom=110.0),
        word("4", 480.0, 490.0, top=100.0, bottom=110.0),
    ]

    frames = detect_frames(layout(left + right))

    assert len(frames) == 2
    first, second = frames
    assert first.area[1] <= second.area[0]
    assert first.header == ["Наименование", "Кол-во"]
    assert second.header == ["Наименование", "Кол-во"]


def test_area_stops_at_stamp() -> None:
    """Область таблицы не опускается ниже штампа."""
    words = ruled_header() + [
        word("Болт", 50.0, 120.0, top=100.0, bottom=110.0),
        word("10", 340.0, 355.0, top=100.0, bottom=110.0),
    ]
    sheet = layout(
        words,
        h_rules=[h_rule(40.0), h_rule(70.0)],
        v_rules=[
            v_rule(40.0, bottom=750.0),
            v_rule(260.0, bottom=750.0),
            v_rule(330.0, bottom=750.0),
            v_rule(560.0, bottom=750.0),
        ],
        stamp_top=_STAMP_TOP,
    )

    frames = detect_frames(sheet)

    assert len(frames) == 1
    assert frames[0].area[3] == _STAMP_TOP


def test_two_ruled_tables_side_by_side() -> None:
    """Две таблицы на линиях дают две рамки с непересекающимися областями."""
    left_words = [
        word("Наименование", 50.0, 200.0),
        word("Кол-во", 210.0, 250.0),
        word("Болт", 50.0, 120.0, top=100.0, bottom=110.0),
        word("10", 210.0, 225.0, top=100.0, bottom=110.0),
    ]
    right_words = [
        word("Наименование", 320.0, 470.0),
        word("Кол-во", 480.0, 530.0),
        word("Гайка", 320.0, 390.0, top=100.0, bottom=110.0),
        word("4", 480.0, 490.0, top=100.0, bottom=110.0),
    ]
    sheet = layout(
        left_words + right_words,
        h_rules=[h_rule(40.0), h_rule(70.0)],
        v_rules=[
            v_rule(40.0),
            v_rule(205.0),
            v_rule(255.0),
            v_rule(310.0),
            v_rule(475.0),
            v_rule(540.0),
        ],
    )

    frames = detect_frames(sheet)

    assert len(frames) == 2
    first, second = frames
    assert first.area[1] <= second.area[0]
    assert first.columns == [(40.0, 205.0), (205.0, 255.0)]
    assert second.columns == [(310.0, 475.0), (475.0, 540.0)]
    assert first.roles == {"name": 0, "qty": 1}
    assert second.roles == {"name": 0, "qty": 1}


def test_no_quantity_word_no_frame() -> None:
    """Без слова «кол» заголовок не опознаётся как таблица."""
    words = [
        word("Наименование", 50.0, 250.0),
        word("Ед. изм.", 270.0, 330.0),
        word("Болт", 50.0, 120.0, top=100.0, bottom=110.0),
    ]

    assert detect_frames(layout(words)) == []


def test_raw_table_defaults() -> None:
    """Сырая таблица создаётся с пустыми строками и без линий."""
    table = RawTable(page=1, header=["Наименование", "Кол-во"], roles={"name": 0, "qty": 1})

    assert table.rows == []
    assert table.row_gaps == []
    assert table.caption == ""
    assert table.ruled is False


def test_frame_is_dataclass() -> None:
    """Рамка таблицы — обычный dataclass с полями заголовка и области."""
    frame = TableFrame(page=2, header=["Наименование"], roles={"name": 0}, area=(0.0, 1.0, 2.0, 3.0))

    assert frame.page == 2
    assert frame.header_bottom == 0.0


@pytest.mark.parametrize("lines", [(205.0, 255.0), (40.0, 45.0)], ids=["слева", "справа"])
def test_open_side_of_name_column(lines: tuple[float, ...]) -> None:
    """Слева или справа от «Наименование» нет линии: таблица читается по словам шапки."""
    words = [
        word("Наименование", 50.0, 200.0),
        word("Кол-во", 210.0, 250.0),
        word("Болт", 50.0, 120.0, top=75.0, bottom=85.0),
        word("10", 215.0, 225.0, top=75.0, bottom=85.0),
    ]

    tables = find_tables(layout(words, v_rules=[v_rule(x, bottom=90.0) for x in lines]))

    assert [(table.header, table.rows) for table in tables] == [
        (["Наименование", "Кол-во"], [["Болт", "10"]])
    ]
