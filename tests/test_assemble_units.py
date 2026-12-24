from tender.assemble.units import finish_units
from tender.schema import Position, SourceRef


def _pdf_table_source(name: str = "spec.pdf") -> SourceRef:
    return SourceRef(file=name, table=1)


def test_strips_unit_tail_and_sets_empty_unit() -> None:
    position = Position(name="Шкаф АБ-1, шт", unit=None)

    finish_units([position])

    assert position.name == "Шкаф АБ-1"
    assert position.unit == "шт"
    assert position.flags == []


def test_strips_meter_tail_with_dot() -> None:
    position = Position(name="Лоток 200х100 мм, м.", unit=None)

    finish_units([position])

    assert position.name == "Лоток 200х100 мм"
    assert position.unit == "м"


def test_keeps_existing_unit_and_does_not_strip_it() -> None:
    position = Position(name="Кабель ВВГ 3х2,5, м", unit="м")

    finish_units([position])

    assert position.name == "Кабель ВВГ 3х2,5"
    assert position.unit == "м"


def test_does_not_change_name_without_comma_before_unit() -> None:
    position = Position(name="Труба 20 мм", unit=None)

    finish_units([position])

    assert position.name == "Труба 20 мм"
    assert position.unit is None
    assert position.flags == []


def test_applies_meter_default_for_pdf_table_quantity() -> None:
    position = Position(
        name="Кабель силовой ВВГнг",
        quantity=125.5,
        unit=None,
        sources=[_pdf_table_source()],
    )

    finish_units([position])

    assert position.unit == "м"
    assert position.flags == ["unit_default"]


def test_applies_piece_default_for_integer_pdf_table_quantity() -> None:
    position = Position(
        name="Стеллаж секционный",
        quantity=4,
        unit=None,
        sources=[_pdf_table_source()],
    )

    finish_units([position])

    assert position.unit == "шт"
    assert position.flags == ["unit_default"]


def test_does_not_apply_default_without_pdf_table_source() -> None:
    position = Position(
        name="Кабель силовой ВВГнг",
        quantity=125.5,
        unit=None,
        sources=[SourceRef(file="spec.xlsx", sheet="Лист1")],
    )

    finish_units([position])

    assert position.unit is None
    assert position.flags == []


def test_does_not_apply_default_without_quantity() -> None:
    position = Position(
        name="Металлорукав гибкий",
        quantity=None,
        unit=None,
        sources=[_pdf_table_source()],
    )

    finish_units([position])

    assert position.unit is None
    assert position.flags == []


def test_does_not_convert_individual_details_to_kg() -> None:
    position = Position(
        name="Крепёж комплект",
        quantity=2.5,
        unit=None,
        sources=[_pdf_table_source()],
    )

    finish_units([position])

    assert position.unit is None
    assert position.flags == []


def test_returns_same_positions_list() -> None:
    positions = [Position(name="Шкаф АБ-1, шт")]

    result = finish_units(positions)

    assert result is positions
    assert result[0].name == "Шкаф АБ-1"
    assert result[0].unit == "шт"


def test_cable_clamp_does_not_make_box_a_cable() -> None:
    """Единица берётся по самому изделию, а не по тому, чем оно снабжено."""
    box = Position(name="Ящик с кабельным зажимом", quantity=5, sources=[_pdf_table_source()])
    cable = Position(name="Кабель с алюминиевой оболочкой", quantity=5, sources=[_pdf_table_source()])

    finish_units([box, cable])

    assert (box.unit, cable.unit) == ("шт", "м")
