"""Тесты чистых функций главного экрана: сборка, отбор, цвет, количество."""

from __future__ import annotations

import pytest

from tender.edits import Edits, RowEdit
from tender.schema import Category, Position, SourceRef
from tender.ui.rows import (
    Row,
    build_rows,
    filter_rows,
    format_quantity,
    parse_quantity,
    row_color,
    row_mark,
)


def make_position(
    name: str = "Болет",
    *,
    mark: str | None = None,
    quantity: float | None = 10.0,
    unit: str | None = "шт",
    category: Category | None = None,
    group: str | None = None,
    customer_supplied: bool = False,
    note: str = "",
    confidence: float | None = None,
    qty_conflict: bool = False,
    flags: list[str] | None = None,
) -> Position:
    """Синтетическая позиция для тестов."""
    return Position(
        name=name,
        mark=mark,
        quantity=quantity,
        unit=unit,
        category=category,
        group=group,
        customer_supplied=customer_supplied,
        note=note,
        sources=[SourceRef(file="vor.pdf", sheet="1", page=1, row=2, table=3)],
        confidence=confidence,
        qty_conflict=qty_conflict,
        flags=list(flags or []),
    )


def test_parse_quantity_accepts_spaces_and_comma() -> None:
    """Пробелы, неразрывный пробел и запятая разбираются в число."""
    assert parse_quantity("1 250,5") == 1250.5
    assert parse_quantity("1\u00a0250,5") == 1250.5
    assert parse_quantity("12") == 12.0
    assert parse_quantity("0.5") == 0.5


def test_parse_quantity_empty_is_none() -> None:
    """Пустая строка и строка из пробелов означают «количества нет»."""
    assert parse_quantity("") is None
    assert parse_quantity("  ") is None


@pytest.mark.parametrize("text", ["12 шт", "-5", "1,2,3", "nan"])
def test_parse_quantity_rejects_junk(text: str) -> None:
    """Текст с единицами, минус, две запятые и «nan» не являются числом."""
    with pytest.raises(ValueError, match="Количество должно быть числом"):
        parse_quantity(text)


def test_format_quantity_examples() -> None:
    """Целые числа без дробной части, дробные с запятой, пустое значение."""
    assert format_quantity(120.0) == "120"
    assert format_quantity(1250.5) == "1250,5"
    assert format_quantity(0.0038) == "0,0038"
    assert format_quantity(100000.0) == "100000"
    assert format_quantity(None) == ""


@pytest.mark.parametrize("value", [120.0, 1250.5, 0.0038, 100000.0, 0.5])
def test_quantity_round_trip(value: float) -> None:
    """Разбор показанного числа возвращает то же значение."""
    assert parse_quantity(format_quantity(value)) == value


def test_build_rows_keeps_order_and_skips_deleted() -> None:
    """Изменённая, отмеченная и удалённая строки плюс добавленная позиция."""
    positions = [
        make_position("Болет"),
        make_position("Гайка"),
        make_position("Шайба"),
    ]
    edits = Edits(
        base="abc",
        rows=[
            RowEdit(
                index=0,
                before=positions[0],
                after=make_position("Болет", quantity=12.0),
            ),
            RowEdit(index=1, before=positions[1], checked=True),
            RowEdit(index=2, before=positions[2], deleted=True),
        ],
        added=[make_position("Кронштейн")],
    )

    rows = build_rows(positions, edits)

    assert [row.index for row in rows] == [0, 1, None]
    assert rows[0].edited is True
    assert rows[0].checked is False
    assert rows[0].position.quantity == 12.0
    assert rows[1].edited is False
    assert rows[1].checked is True
    assert rows[2].added_no == 0
    assert rows[2].index is None
    assert rows[2].position.name == "Кронштейн"


def test_row_color_priority() -> None:
    """Расхождение количеств важнее спорности, спорность важнее Заказчика."""
    conflict = Row(index=0, added_no=None, position=make_position(qty_conflict=True, confidence=0.1))
    assert row_color(conflict) == "#ffe3e3"

    weak = Row(index=0, added_no=None, position=make_position(confidence=0.1))
    assert row_color(weak) == "#fff3bf"

    customer = Row(index=0, added_no=None, position=make_position(customer_supplied=True))
    assert row_color(customer) == "#e9ecef"

    plain = Row(index=0, added_no=None, position=make_position())
    assert row_color(plain) is None


def test_filter_rows_only_check() -> None:
    """Отбор спорных строк оставляет только позиции с низкой уверенностью."""
    rows = [
        Row(index=0, added_no=None, position=make_position("Болет", confidence=0.1)),
        Row(index=1, added_no=None, position=make_position("Гайка", confidence=0.9)),
    ]
    assert [row.position.name for row in filter_rows(rows, only_check=True)] == ["Болет"]


def test_filter_rows_by_category_and_group() -> None:
    """Категория и группа сравниваются на равенство, ``None`` означает «все»."""
    rows = [
        Row(index=0, added_no=None, position=make_position("Болет", category=Category.MATERIAL, group="Металл")),
        Row(index=1, added_no=None, position=make_position("Насос", category=Category.EQUIPMENT, group="Оборудование")),
    ]
    assert [row.position.name for row in filter_rows(rows, category=Category.EQUIPMENT)] == ["Насос"]
    assert [row.position.name for row in filter_rows(rows, group="Металл")] == ["Болет"]
    assert len(filter_rows(rows)) == 2


def test_filter_rows_by_text_case_insensitive_and_by_mark() -> None:
    """Поиск не зависит от регистра и находит часть марки."""
    rows = [
        Row(index=0, added_no=None, position=make_position("Дверь стальная", mark="Д1")),
        Row(index=1, added_no=None, position=make_position("Окно", mark="О2")),
    ]
    assert [row.position.name for row in filter_rows(rows, text="дВЕРЬ")] == ["Дверь стальная"]
    assert [row.position.name for row in filter_rows(rows, text="1")] == ["Дверь стальная"]
    assert len(filter_rows(rows, text="   ")) == 2


def test_row_mark() -> None:
    """Подписи: добавленная строка, изменённая и изменённая с проверкой."""
    added = Row(index=None, added_no=0, position=make_position())
    assert row_mark(added) == "добавлено"

    edited = Row(index=0, added_no=None, position=make_position(), edited=True)
    assert row_mark(edited) == "изменено"

    both = Row(index=0, added_no=None, position=make_position(), edited=True, checked=True)
    assert row_mark(both) == "изменено; проверено"

    plain = Row(index=0, added_no=None, position=make_position())
    assert row_mark(plain) == ""
