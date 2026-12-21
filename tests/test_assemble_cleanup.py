"""Тесты отсева строк, не являющихся позициями оборудования и материалов."""

from __future__ import annotations

import pytest

from tender.assemble.cleanup import clean_positions
from tender.schema import Position, PositionList, SourceRef

# Позиции, которые обязаны остаться в перечне.
KEPT_NAMES = [
    "Монтажная пена",
    "Прокладка паронитовая",
    "Испытательный блок",
    "Измерительный прибор",
    "Обучение",
]


def make_position(
    name: str,
    *,
    quantity: float | None = 1.0,
    unit: str | None = "шт",
    section: str | None = None,
    note: str | None = None,
    sources: list[SourceRef] | None = None,
) -> Position:
    """Собрать позицию с разумными значениями по умолчанию."""
    return Position(
        name=name,
        quantity=quantity,
        unit=unit,
        section=section,
        note=note,
        sources=sources if sources is not None else [SourceRef(file="ТЗ.pdf", page=3)],
    )


def make_list(*positions: Position) -> PositionList:
    return PositionList(tender="Тест", origin="pipeline", positions=list(positions))


def reasons_of(positions: list[Position]) -> list[str]:
    return [item.reason for item in positions]


def test_legend_two_spellings() -> None:
    kept, rejected = clean_positions(
        make_list(
            make_position("Условные обозначения к чертежу", quantity=None),
            make_position("Условные обозначения", quantity=None),
            make_position("Условные обозначения к плану размещения", quantity=None),
        )
    )
    assert reasons_of(rejected) == ["легенда чертежа", "легенда чертежа"]
    assert kept == []


def test_legend_long_name_without_quantity() -> None:
    long_name = "Стенд информационный с описанием состава поставки и порядком монтажа" * 5
    assert len(long_name) > 200
    kept, rejected = clean_positions(make_list(make_position(long_name, quantity=None)))
    assert reasons_of(rejected) == ["легенда чертежа"]
    assert kept == []


def test_group_row_two_spellings() -> None:
    kept, rejected = clean_positions(
        make_list(
            make_position("Оборудование"),
            make_position("Материалы и изделия"),
        )
    )
    assert reasons_of(rejected) == ["строка-группа", "строка-группа"]
    assert kept == []


def test_work_two_spellings() -> None:
    kept, rejected = clean_positions(
        make_list(
            make_position("Монтаж стеллажа"),
            make_position("Прокладка кабеля в траншее"),
        )
    )
    assert reasons_of(rejected) == ["работа", "работа"]
    assert kept == []


def test_work_price_unit() -> None:
    kept, rejected = clean_positions(
        make_list(
            make_position("Услуги автокрана", unit="1000 шт.-часов"),
            make_position("Аренда формы", unit="1000 руб."),
        )
    )
    assert reasons_of(rejected) == ["работа", "работа"]
    assert kept == []


def test_machines_two_spellings() -> None:
    kept, rejected = clean_positions(
        make_list(
            make_position("Бетономешалка", section="Машины и механизмы"),
            make_position("Кран башенный", section="Ведомость потребностей в машинах"),
        )
    )
    assert reasons_of(rejected) == ["машины и механизмы", "машины и механизмы"]
    assert kept == []


def test_waste_two_spellings() -> None:
    kept, rejected = clean_positions(
        make_list(
            make_position("Отход металлопроката", section="Металлы"),
            make_position("Мусор строительный", section="Материалы"),
        )
    )
    assert reasons_of(rejected) == ["отходы", "отходы"]
    assert kept == []


def test_existing_equipment_two_spellings() -> None:
    kept, rejected = clean_positions(
        make_list(
            make_position("Насос существующий", quantity=None),
            make_position("Дымовая труба, существующее оборудование", quantity=None),
        )
    )
    assert reasons_of(rejected) == ["существующее оборудование", "существующее оборудование"]
    assert kept == []


def test_stuck_rows_two_spellings() -> None:
    kept, rejected = clean_positions(
        make_list(
            make_position("Профильная труба 40х20", note="12 3 4"),
            make_position("Болт М12", note="5,5 6 7 8"),
        )
    )
    assert reasons_of(rejected) == ["слипшиеся строки таблицы", "слипшиеся строки таблицы"]
    assert kept == []


def test_norm_two_spellings() -> None:
    kept, rejected = clean_positions(
        make_list(
            make_position("ГОСТ 12.1.003-2018"),
            make_position("СП 48.13330.2019"),
        )
    )
    assert reasons_of(rejected) == ["норматив или документ", "норматив или документ"]
    assert kept == []


def test_text_without_quantity_two_spellings() -> None:
    docx = SourceRef(file="ТЗ.docx", snippet="Поставить шкал")
    kept, rejected = clean_positions(
        make_list(
            make_position("Шкаф управления", quantity=None, sources=[docx]),
            make_position("Кабель ВВГнг", quantity=None, sources=[docx]),
        )
    )
    assert reasons_of(rejected) == ["в тексте без количества", "в тексте без количества"]
    assert kept == []


def test_kept_positions_survive() -> None:
    positions = [
        make_position("Монтажная пена"),
        make_position("Прокладка паронитовая"),
        make_position("Испытательный блок"),
        make_position("Измерительный прибор"),
        make_position("Обучение"),
    ]
    kept, rejected = clean_positions(make_list(*positions))
    assert rejected == []
    assert [item.name for item in kept] == KEPT_NAMES


def test_not_in_supply_is_flagged_and_kept() -> None:
    kept, rejected = clean_positions(
        make_list(make_position("Вентлятор", note="Не входит в поставку"))
    )
    assert rejected == []
    assert len(kept) == 1
    assert "not_in_supply" in kept[0].flags


def test_dismantled_positions_are_ignored() -> None:
    """Позиции из dismantled.json не попадают в перечень и ничего не отсеивают."""
    positions = [make_position("Стеллаж металлический"), make_position("Крепёж")]
    kept, rejected = clean_positions(make_list(*positions))
    assert rejected == []
    assert [item.name for item in kept] == ["Стеллаж металлический", "Крепёж"]


def test_input_objects_are_not_modified() -> None:
    source = make_list(make_position("Вентлятор", note="Не входит в поставку"))
    before = source.model_dump()
    kept, _ = clean_positions(source)
    assert source.model_dump() == before
    assert kept[0] is not source.positions[0]
    assert source.positions[0].flags == []


@pytest.mark.parametrize("unit", ["шт", "м", "м2", "компл", "т", "л", "кг"])
def test_ordinary_units_are_not_rejected(unit: str) -> None:
    kept, rejected = clean_positions(make_list(make_position("Стеллаж", unit=unit)))
    assert rejected == []
    assert [item.name for item in kept] == ["Стеллаж"]
