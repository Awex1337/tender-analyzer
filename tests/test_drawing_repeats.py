"""Чертёж повторяет ведомость того же тома (придуманные ведомости)."""

from __future__ import annotations

import pytest

from tender.assemble.drawing import _noted_rows
from tender.assemble.drawing_repeats import fold_drawing_repeats
from tender.assemble.merge import build_positions, merge_documents, sum_within
from tender.extract.pdf_spec import PageData, page_context
from tender.pdf.layout import PageLayout
from tender.schema import Position, SourceRef

Row = tuple  # (название, марка, количество, единица)

_COMMON: list[Row] = [
    ("Рейка учебная 11", None, 2, "шт"),
    ("Скоба учебная 12", None, 3, "шт"),
    ("Валик учебный 13", None, 4, "шт"),
]


def _table(rows: list[Row], page: int, drawing: bool, file: str = "том.pdf") -> list[Position]:
    return [
        Position(
            name=name,
            mark=mark,
            quantity=quantity,
            unit=unit,
            sources=[SourceRef(file=file, page=page, table=page, row=number, drawing=drawing)],
        )
        for number, (name, mark, quantity, unit) in enumerate(rows, start=1)
    ]


def _fold(statement: list[Row], drawing: list[Row]) -> list[Position]:
    """Свести ведомость и чертёж, на котором, кроме проверяемых строк, стоят три общие."""
    rows = [*_table([*_COMMON, *statement], 1, False), *_table([*_COMMON, *drawing], 9, True)]
    result, folded = fold_drawing_repeats(rows)
    assert folded == len(rows) - len(result)
    assert folded >= len(_COMMON)
    return result[len(_COMMON) :]


def test_same_rows_become_one_with_both_sources() -> None:
    (position,) = _fold([("Щиток 20 А", None, 5, "шт")], [("Щиток 20 А", None, 5, None)])
    assert (position.quantity, position.unit, position.note) == (5, "шт", None)
    assert [(s.page, s.drawing) for s in position.sources] == [(1, False), (9, True)]


def test_quantity_per_set_goes_to_note() -> None:
    """На чертеже количество на один комплект: остаётся общее, меньшее видно в примечании."""
    (position,) = _fold([("Болт", "М9х30", 52, "шт")], [("Болт", None, 5, None)])
    assert position.quantity == 52
    assert position.note == "на чертеже (с. 9): 5"
    (item,) = merge_documents(sum_within([position], {}))
    (built,) = build_positions(item)
    assert built.quantity == 52 and not built.qty_conflict


def test_second_unit_of_statement_is_compared() -> None:
    """В ведомости «кг / м2», на чертеже только метры квадратные."""
    statement = _table([*_COMMON, ("Краска серая", "КУ-1", 0.9, "кг")], 1, False)
    statement[-1].note = "то же количество: 6 м2; ТУ 1"
    drawing = _table([*_COMMON, ("Краска серая", None, 6, "м2")], 9, True)
    assert len(fold_drawing_repeats([*statement, *drawing])[0]) == 4


@pytest.mark.parametrize(
    ("statement", "drawing"),
    [
        pytest.param(("Болт", "М9х30", 52, "шт"), ("Болт", "М7х30", 5, "шт"), id="другой размер"),
        pytest.param(("Кабель 1 кВ", "АБВ 3х7", 90, "м"), ("Кабель 1 кВ", "АБВ 4х7", 90, "м"), id="другое сечение"),
        pytest.param(("Краска серая", "КУ-1", 9, "кг"), ("Краска серая", "ПУ-2", 9, "кг"), id="другая марка"),
        pytest.param(("Аппарат 7 кВ ФЫЦ", None, 2, "шт"), ("Аппарат 7 кВ ЩЮЭ", None, 2, "шт"), id="буквенная марка"),
        pytest.param(("Аппарат 7 кВ", "ФЫЦ", 9, "шт"), ("Аппарат 7 кВ", "ЩЮЭ", 2, "шт"), id="буквенная марка, меньше"),
        pytest.param(("Зажим 12345", None, 2, "шт"), ("Зажим 67890", None, 2, "шт"), id="каталожные номера"),
        pytest.param(("Зажим", "12345 ZZ", 9, "шт"), ("Зажим", "67890 ZZ", 2, "шт"), id="каталожные номера, меньше"),
        pytest.param(("Щиток 20 А", None, 5, "шт"), ("Щиток 20 А", None, 6, "шт"), id="на чертеже больше"),
        pytest.param(("Щиток", None, 5, "шт"), ("Щиток уличный", None, 5, "шт"), id="уточнение на чертеже"),
        pytest.param(("Болт анкерный", None, 5, "шт"), ("Болт", None, 5, "шт"), id="слишком общее название"),
        pytest.param(("Щиток уличный", None, 5, "шт"), ("Щиток уличный", None, None, None), id="без количества"),
        pytest.param(("Провод синий", None, 90, "м"), ("Провод синий", None, 5, "шт"), id="другая единица"),
    ],
)
def test_different_items_stay_apart(statement: Row, drawing: Row) -> None:
    assert len(_fold([statement], [drawing])) == 2


@pytest.mark.parametrize(
    ("statement", "drawing"),
    [
        pytest.param(("Щиток 20 А", None, 2, "шт"), ("Щиток 20 А", "QF1, QF2", 2, None), id="место на схеме"),
        pytest.param(("Лампа 7 Вт", "ЛУЧ-1 0", 2, "шт"), ("Лампа 7 Вт", "ЛУЧ-10", 2, "шт"), id="перенос в марке"),
        pytest.param(("Зажим", "АБ-7", 2, "шт"), ("Зажим АБ‐7", None, 2, "шт"), id="марка в названии и дефис"),
        pytest.param(("Хомут белый", "3х90", 8, "уп"), ("Хомут белый", "12345 ZZ", 1, None), id="каталожный номер"),
        pytest.param(("Держатель", "АБ-7", 9, "м"), ("Держатель", "АБ-7", 9, "шт"), id="единица с ошибкой"),
    ],
)
def test_same_item_written_differently(statement: Row, drawing: Row) -> None:
    (position,) = _fold([statement], [drawing])
    assert (position.quantity, position.unit) == statement[2:]


def test_nearest_quantity_wins_and_row_is_used_once() -> None:
    """Две строки чертежа не могут повторять одну строку ведомости."""
    result = _fold(
        [("Гайка", "М9", 50, "шт"), ("Гайка", "М9", 72, "шт")],
        [("Гайка", None, 72, None), ("Гайка", None, 50, None), ("Гайка", None, 7, None)],
    )
    assert [(p.quantity, len(p.sources), p.note) for p in result] == [(50, 2, None), (72, 2, None), (7, 1, None)]


def test_mark_from_drawing_is_kept() -> None:
    (position,) = _fold([("Стойка медная", None, 16, "шт")], [("Стойка медная", "АБ-7", 16, None)])
    assert position.mark == "АБ-7"


@pytest.mark.parametrize(
    ("statement", "drawing", "mark", "note"),
    [
        (("Кабель гибкий", None, 90, "м"), ("Кабель гибкий ФЫЦ 3х7", None, 90, "м"), "ФЫЦ 3х7", None),
        (("Кабель гибкий", None, 90, "м"), ("Кабель гибкий ФЫЦ 3 х 7", None, 90, "м"), "ФЫЦ 3х7", None),
        (("Лампа белая", None, 9, "шт"), ("Лампа белая 7 Вт", None, 9, "шт"), None, "на чертеже (с. 9): Лампа белая 7 Вт"),
        (("Лампа", "ЛУЧ-1 0", 2, "шт"), ("Лампа", "ЛУЧ-10", 2, "шт"), "ЛУЧ-1 0", None),
        (("Кабель гибкий", "ФЫЦ", 90, "м"), ("Кабель гибкий ФЫЦ 3х7", None, 90, "м"), "ФЫЦ", "на чертеже (с. 9): 3х7"),
        (("Хомут белый", "3х90", 8, "уп"), ("Хомут белый", "12345", 1, None), "3х90", "на чертеже (с. 9): 12345, 1"),
    ],
)
def test_designation_from_drawing_is_not_lost(statement: Row, drawing: Row, mark: str, note: str | None) -> None:
    (position,) = _fold([statement], [drawing])
    assert (position.name, position.mark, position.note) == (statement[0], mark, note)


def test_mark_known_only_from_note_fills_empty_mark() -> None:
    statement = _table([*_COMMON, ("Стойка медная", None, 16, "шт")], 1, False)
    statement[-1].note = "АБ-7"
    drawing = _table([*_COMMON, ("Стойка медная", "АБ-7", 2, None)], 9, True)
    position = fold_drawing_repeats([*statement, *drawing])[0][-1]
    assert (position.mark, position.note) == ("АБ-7", "АБ-7; на чертеже (с. 9): 2")


def test_drawings_with_different_marks_do_not_share_one_row() -> None:
    """В ведомости общее название, а два чертежа называют разные марки."""
    rows = _table([*_COMMON, ("Реле", None, 2, "шт")], 1, False)
    for page, mark in ((8, "АБ-7"), (9, "АБ-9")):
        rows += _table([*_COMMON, ("Реле", mark, 2, "шт")], page, True)
    result, _ = fold_drawing_repeats(rows)
    assert [p.mark for p in result if p.name == "Реле"] == ["АБ-7", "АБ-9"]


def test_two_drawings_or_two_text_tables_are_separate_needs() -> None:
    """Два одинаковых шкафа на двух листах — две потребности."""
    for drawing in (False, True):
        rows = [*_table(_COMMON, 1, drawing), *_table(_COMMON, 2, drawing)]
        assert fold_drawing_repeats(rows) == (rows, 0)


def test_other_volume_is_not_touched() -> None:
    rows = [*_table(_COMMON, 1, False), *_table(_COMMON, 9, True, file="другой.pdf")]
    assert fold_drawing_repeats(rows) == (rows, 0)


def test_drawing_with_its_own_equipment_is_not_touched() -> None:
    """Пара случайных совпадений не делает чертёж повтором ведомости."""
    own = [(f"Прибор {word}", None, 1, "шт") for word in ("левый", "правый", "верхний", "нижний")]
    rows = [*_table(_COMMON, 1, False), *_table([*_COMMON, *own], 9, True)]
    assert fold_drawing_repeats(rows) == (rows, 0)


def test_input_is_not_changed() -> None:
    rows = [*_table(_COMMON, 1, False), *_table(_COMMON, 9, True)]
    before = [p.model_copy(deep=True) for p in rows]
    fold_drawing_repeats(rows)
    assert rows == before


@pytest.mark.parametrize(
    ("size", "code", "drawing"),
    [
        ((595, 842), None, False),
        ((1191, 842), None, True),
        ((1191, 842), "7-АБ-ЭС.ГЧ2", True),
        ((1191, 842), "7-АБ-ЭС.ТЧ2", False),
        ((1191, 842), "7-АБ-ЭС.СО", False),
    ],
)
def test_sheet_kind(size: tuple[float, float], code: str | None, drawing: bool) -> None:
    """Чертёж больше А4, и шифр не относит его к тексту или спецификации."""
    layout = PageLayout(number=1, width=size[0], height=size[1], sheet_code=code)
    assert page_context("том.pdf", PageData(number=1, layout=layout), 1).drawing is drawing


def test_old_review_finds_row_on_drawing() -> None:
    """Замечание записано до появления пометки «лист чертежа»."""
    (row,) = _table([("Щиток", None, 5, "шт")], 9, True)
    old = row.sources[0].model_copy(update={"drawing": False})
    assert _noted_rows([row], {}, old, old) == [row]
