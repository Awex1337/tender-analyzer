"""Тесты узловых конструкций: умножение строк, агрегация металла и отклонение заголовков."""

from __future__ import annotations

import pytest

from tender.assemble.nodes import apply_nodes
from tender.schema import Category, Position, SourceRef

FILE = "TECH/1.pdf"


def make_position(
    name: str,
    *,
    quantity: float | None = 1.0,
    unit: str | None = "шт",
    page: int | None = 1,
    table: int | None = 1,
    characteristics: str | None = None,
    **kwargs: object,
) -> Position:
    """Позиция перечня с источником на странице PDF."""
    sources = []
    if page is not None and table is not None:
        sources = [SourceRef(file=FILE, page=page, table=table)]
    return Position(
        name=name,
        quantity=quantity,
        unit=unit,
        characteristics=characteristics,
        sources=sources,
        **kwargs,  # type: ignore[arg-type]
    )


def page_one() -> list[Position]:
    """Страница 1: «Рама Р-1» 8 шт."""
    return [make_position("Рама Р-1", quantity=8.0)]


def page_two(mass: float | None = 50.0) -> list[Position]:
    """Страница 2: заголовок узла и строки metal/крепёж/итог."""
    heading = make_position(
        "Рама Р-1",
        quantity=None,
        unit=None,
        page=2,
        characteristics=f"Масса кг: {mass:g}" if mass is not None else None,
    )
    return [
        make_position("Брус", quantity=6.0, page=2),
        heading,
        make_position("Лист", quantity=3.0, page=2, characteristics="Масса кг: 10"),
        make_position("Швеллер", quantity=2.0, page=2, characteristics="Масса кг: 10"),
        make_position("Болт", quantity=4.0, page=2),
        make_position("Песок, итого объем", quantity=40.0, unit="м3", page=2),
    ]


def test_node_code_ignores_decimal_suffix() -> None:
    """«Брус Б-1,6» не даёт код узла, «Рама Р-1» — даёт."""
    assert apply_nodes([make_position("Брус Б-1,6", quantity=6.0)])[0][0].quantity == 6.0


def test_metal_aggregation() -> None:
    """Строки металла уходят в NodeDetail, заголовок становится «Металл для: …»."""
    kept, rejected, details = apply_nodes(page_one() + page_two())

    assert [p.name for p in kept] == [
        "Рама Р-1",
        "Брус",
        "Металл для: Рама Р-1",
        "Болт",
        "Песок, итого объем",
    ]

    bрус = kept[1]
    assert bрус.quantity == 48.0
    assert "node_multiplied" in bрус.flags
    assert bрус.note == "на узел р-1: 6 × 8"

    metal = kept[2]
    assert metal.quantity == 400.0
    assert metal.unit == "кг"
    assert metal.category == Category.MATERIAL
    assert "node_metal" in metal.flags
    assert metal.sources == [SourceRef(file=FILE, page=2, table=1)]

    bolt = kept[3]
    assert bolt.quantity == 32.0
    assert "node_multiplied" in bolt.flags
    assert bolt.note == "на узел р-1: 4 × 8"

    assert kept[4].quantity == 40.0

    assert [d.node for d in details] == ["Рама Р-1", "Рама Р-1"]
    assert [d.position.name for d in details] == ["Лист", "Швеллер"]
    assert [d.position.quantity for d in details] == [3.0, 2.0]
    assert [d.count for d in details] == [8.0, 8.0]

    assert [r.position.name for r in rejected] == []


def test_mismatched_mass_keeps_rows_and_rejects_heading() -> None:
    """Масса заголовка 70 не сходится: строки умножены, заголовок отклонён."""
    kept, rejected, details = apply_nodes(page_one() + page_two(mass=70.0))

    assert [p.name for p in kept] == [
        "Рама Р-1",
        "Брус",
        "Лист",
        "Швеллер",
        "Болт",
        "Песок, итого объем",
    ]
    assert kept[1].quantity == 48.0
    assert kept[1].note == "на узел р-1: 6 × 8"
    assert kept[2].quantity == 24.0
    assert kept[3].quantity == 16.0
    assert kept[2].note == "на узел р-1: 3 × 8; масса узла не сошлась"
    assert kept[3].note == "на узел р-1: 2 × 8; масса узла не сошлась"
    assert kept[4].quantity == 32.0
    assert kept[5].quantity == 40.0

    assert [r.position.name for r in rejected] == ["Рама Р-1"]
    assert rejected[0].reason == "заголовок узла"
    assert details == []


def test_page_without_headings_unchanged() -> None:
    """Страница без заголовков остаётся без изменений."""
    rows = [
        make_position("Лист стальной", quantity=3.0, page=1),
        make_position("Болт М12", quantity=4.0, page=1),
    ]
    kept, rejected, details = apply_nodes(rows)

    assert kept == rows
    assert rejected == []
    assert details == []


def test_node_continues_in_next_table_of_same_page() -> None:
    """Заголовок и строки в разных таблицах одной страницы обрабатываются вместе."""
    rows = page_one() + [
        make_position("Рама Р-1", quantity=None, unit=None, page=2, table=1),
        make_position("Лист", quantity=3.0, page=2, table=1),
        make_position("Швеллер", quantity=2.0, page=2, table=2),
        make_position("Болт", quantity=4.0, page=2, table=2),
    ]
    kept, rejected, details = apply_nodes(rows)

    assert [p.name for p in kept] == ["Рама Р-1", "Лист", "Швеллер", "Болт"]
    assert [p.quantity for p in kept] == [8.0, 24.0, 16.0, 32.0]
    assert [d.position.name for d in details] == []
    assert [r.position.name for r in rejected] == ["Рама Р-1"]


def test_positions_without_sources_are_untouched() -> None:
    """Позиции без источников и без таблицы не попадают в страницу PDF."""
    rows = [
        make_position("Рама Р-1", quantity=8.0, page=None, table=None),
        make_position("Рама Р-1", quantity=None, unit=None, page=None, table=None),
        make_position("Лист", quantity=3.0, page=1, table=None),
    ]
    kept, rejected, details = apply_nodes(rows)

    assert kept == rows
    assert rejected == []
    assert details == []


def test_input_positions_are_not_modified() -> None:
    """Входные позиции не мутируются."""
    rows = page_one() + page_two()
    snapshot = [p.model_dump() for p in rows]
    apply_nodes(rows)
    assert [p.model_dump() for p in rows] == snapshot


def test_two_headings_with_workbook_count() -> None:
    """Число второго узла задано в ВОР: оба узла собраны, коды заметок — свои."""
    rows = [
        make_position("Рама Р-1", quantity=2.0, page=1),
        Position(
            name="Площадка обслуживания П-1, горячий цинк",
            quantity=8.0,
            unit="компл",
            sources=[SourceRef(file="ВОР.xlsx", sheet="КСР", row=30)],
        ),
        make_position(
            "Рама Р-1",
            quantity=None,
            unit=None,
            page=2,
            characteristics="Масса кг: 50",
        ),
        make_position("Лист", quantity=5.0, page=2, characteristics="Масса кг: 10"),
        make_position("Болт", quantity=4.0, page=2),
        make_position(
            "Площадка П-1",
            quantity=None,
            unit=None,
            page=2,
            characteristics="Масса кг: 20",
        ),
        make_position("Уголок", quantity=2.0, page=2, characteristics="Масса кг: 10"),
        make_position("Гайка", quantity=6.0, page=2),
    ]
    kept, rejected, details = apply_nodes(rows)

    assert [p.name for p in kept] == [
        "Рама Р-1",
        "Площадка обслуживания П-1, горячий цинк",
        "Металл для: Рама Р-1",
        "Болт",
        "Металл для: Площадка П-1",
        "Гайка",
    ]
    assert [p.quantity for p in kept] == [2.0, 8.0, 100.0, 8.0, 160.0, 48.0]
    assert kept[3].note == "на узел р-1: 4 × 2"
    assert kept[5].note == "на узел п-1: 6 × 8"
    assert [d.position.name for d in details] == ["Лист", "Уголок"]
    assert rejected == []


def test_existing_note_is_kept() -> None:
    """Заметка строки сохраняется: текст об узле дописывается через «; »."""
    rows = [
        make_position("Рама Р-1", quantity=2.0, page=1),
        make_position(
            "Рама Р-1",
            quantity=None,
            unit=None,
            page=2,
            characteristics="Масса кг: 50",
        ),
        make_position("Лист", quantity=5.0, page=2, characteristics="Масса кг: 10"),
        make_position("Болт", quantity=4.0, page=2, note="оцинк."),
    ]
    kept, rejected, details = apply_nodes(rows)

    # «Металл для: Рама Р-1» занимает место заголовка, «Лист» уходит в детали узлов,
    # затем идёт умноженный «Болт» с сохранённой заметкой.
    assert [p.name for p in kept] == [
        "Рама Р-1",
        "Металл для: Рама Р-1",
        "Болт",
    ]
    assert kept[2].quantity == 8.0
    assert kept[2].note == "оцинк.; на узел р-1: 4 × 2"
    assert [d.position.name for d in details] == ["Лист"]
    assert rejected == []


def test_quantity_rounding() -> None:
    """Количество округляется не грубее шести знаков."""
    rows = [
        make_position("Рама Р-1", quantity=8.0, page=1),
        make_position("Рама Р-1", quantity=None, unit=None, page=2),
        make_position("Лист", quantity=0.0000003, page=2),
    ]
    kept, _, _ = apply_nodes(rows)
    assert kept[1].quantity == 0.000002


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
