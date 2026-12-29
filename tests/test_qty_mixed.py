"""Строка с несколькими количествами на пути до перечня: модель, сборка, узлы, проверка."""

from __future__ import annotations

from typing import Any

import pytest

from tender.assemble.cleanup import clean_positions
from tender.assemble.merge import build_positions, merge_documents, sum_within
from tender.assemble.nodes import apply_nodes
from tender.extract.pdf_spec import TableContext, table_positions
from tender.extract.vor_formula import fix_unit
from tender.pdf.table import RawTable
from tender.review import check_reasons, needs_check
from tender.schema import QTY_MIXED, Category, Position, PositionList, SourceRef


def _position(row: int, quantity: float | None, mixed: bool = False, **fields: Any) -> Position:
    """Позиция из таблицы; ``sheet`` делает её строкой ВОР, иначе это спецификация PDF."""
    sheet = fields.pop("sheet", None)
    file = fields.pop("file", "Ведомость.xlsx" if sheet else "Спецификация.pdf")
    values: dict[str, Any] = {"name": "Кабель силовой", "mark": "ВВГнг 3х4", "unit": "м", **fields}
    return Position(
        quantity=quantity,
        category=Category.MATERIAL,
        flags=[QTY_MIXED] if mixed else [],
        note="30 / 100" if mixed else None,
        sources=[
            SourceRef(file=file, sheet=sheet, row=row)
            if sheet
            else SourceRef(file=file, page=1, table=1, row=row)
        ],
        **values,
    )


def _assemble(positions: list[Position]) -> list[tuple[float | None, list[str], str | None]]:
    """Количество, пометки и примечание позиций после объединения."""
    items = merge_documents(sum_within(positions, {}))
    return [(p.quantity, p.flags, p.note) for item in items for p in build_positions(item)]


@pytest.mark.parametrize("mixed_first", [True, False])
def test_mixed_row_does_not_borrow_quantity(mixed_first: bool) -> None:
    """Одинаковая строка рядом не отдаёт своё количество и не получает чужую пометку."""
    rows = [_position(1, None, mixed=True), _position(2, 5.0)]
    expected = [(None, [QTY_MIXED], "30 / 100"), (5.0, [], None)]

    result = _assemble(rows if mixed_first else rows[::-1])

    assert result == (expected if mixed_first else expected[::-1])


def test_sum_with_unknown_part_is_empty() -> None:
    """Сумма строк ВОР неизвестна, если неизвестно одно из слагаемых."""
    rows = [_position(1, 5.0, sheet="Л"), _position(2, None, mixed=True, sheet="Л")]

    assert _assemble(rows) == [(None, [QTY_MIXED], "30 / 100; в других строках: 5")]


def test_other_document_gives_quantity_and_flag_stays() -> None:
    """Количество берётся из другого документа, но строка остаётся на проверку."""
    rows = [_position(1, 130.0, sheet="Л"), _position(1, None, mixed=True)]

    assert _assemble(rows) == [(130.0, [QTY_MIXED], "30 / 100")]


def test_mixed_row_needs_check() -> None:
    """Причина видна на экране и на листе «Проверка», даже когда количество известно."""
    position = _position(1, 130.0)
    position.flags.append(QTY_MIXED)

    assert needs_check(position)
    assert check_reasons(position) == ["в ячейке несколько количеств"]


def test_long_joined_name_is_not_a_legend() -> None:
    """Название из слитых позиций длинное, но это не легенда чертежа."""
    name = "Кабель силовой с медными жилами " * 8
    mixed, legend = _position(1, None, mixed=True, name=name), _position(2, None, name=name)

    kept, rejected = clean_positions([mixed, legend])

    assert [p.flags for p in kept] == [[QTY_MIXED]]
    assert [item.position.flags for item in rejected] == [[]]


@pytest.mark.parametrize(
    ("note", "reasons"),
    [
        ("30 / 100", []),
        ("1 / 1 / 1; в запас", []),
        ("1 / 2 / 1 / 4", ["слипшиеся строки таблицы"]),
        ("1 шт / 2 шт / 1 шт / 4 шт; по месту", ["слипшиеся строки таблицы"]),
    ],
)
def test_block_of_stuck_rows_is_rejected(note: str, reasons: list[str]) -> None:
    """Кусок таблицы из многих слипшихся строк уходит в отброшенное с причиной."""
    position = _position(1, None, mixed=True)
    position.note = note

    kept, rejected = clean_positions([position])

    assert [item.reason for item in rejected] == reasons
    assert len(kept) + len(rejected) == 1


def test_mixed_row_is_not_a_node_heading() -> None:
    """Строка без одного количества не становится узлом и не умножает соседние строки."""
    count = _position(1, 8.0, name="Рама Р-1", mark=None, unit="шт", file="План.pdf")
    heading = _position(1, None, mixed=True, name="Рама Р-1", mark=None, unit="шт")
    part = _position(2, 3.0, name="Уголок", mark=None)

    kept, _, _ = apply_nodes([count, heading, part])

    assert [(p.name, p.quantity) for p in kept] == [("Рама Р-1", 8.0), ("Рама Р-1", None), ("Уголок", 3.0)]


def test_flag_is_saved() -> None:
    """Пометка переживает запись и чтение перечня."""
    saved = PositionList(tender="t", origin="pipeline", positions=[_position(1, None, mixed=True)])

    assert PositionList.model_validate_json(saved.model_dump_json()).positions[0].flags == [QTY_MIXED]


class _Model:
    """Модель, которая для любой строки выбирает первое число."""

    def extract_json(self, system: str, user: str, schema: dict, model_cls: type) -> Any:
        rows = [
            {"row_ids": ["r1"], "name": "Кабель", "quantity": 30.0, "unit": "м", "note": "запас"},
            {"row_ids": ["r2"], "name": "Щит", "quantity": None},
            {"row_ids": ["r3"], "name": "Лоток", "quantity": None},
        ]
        return model_cls.model_validate({"rows": rows})


def test_model_does_not_choose_quantity() -> None:
    """Количество, выбранное моделью наугад, отбрасывается; числа уходят в примечание."""
    table = RawTable(
        page=1,
        header=["Наименование", "Кол.", "Ед. изм."],
        roles={"name": 0, "qty": 1, "unit": 2},
        rows=[["Кабель", "30 / 100", "м м"], ["Щит", "по месту", "шт"], ["Лоток", "по месту", "м"]],
        ruled=True,
        mixed_qty=[0],
    )

    result = table_positions(table, TableContext(doc_path="s.pdf", page=1, table_no=1), _Model())

    first = result.positions[0]
    assert (first.quantity, first.flags, first.note) == (None, [QTY_MIXED], "30 / 100; запас")
    assert [p.flags for p in result.positions[1:]] == [[], []]
    assert len(result.warnings) == 1


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("м м", "м"), ("м\nм", "м"), ("шт шт шт", "шт"), ("шт.\nшт.", "шт"), ("кв. м", "м2"), ("мм", "мм"), ("м", "м")],
)
def test_repeated_unit(raw: str, expected: str) -> None:
    """Единица, повторённая в строках ячейки, берётся один раз; настоящие «мм» не меняются."""
    assert fix_unit(raw) == expected


@pytest.mark.parametrize("reverse", [False, True])
def test_unverified_group_cannot_supply_partial_fallback(reverse: bool) -> None:
    """Вторая неполная ведомость тоже не даёт ни одного слагаемого взаймы."""
    rows = []
    for file, known in [("Первая.xlsx", 12), ("Вторая.xlsx", 7)]:
        unknown = _position(2, None, file=file, sheet="Л")
        unknown.flags.append("qty_unverified")
        rows.extend([_position(1, known, file=file, sheet="Л"), unknown])
    items = sum_within(rows[::-1] if reverse else rows, {})
    assert [item.members[0].quantity for item in items] == [None, None]
    merged, = merge_documents(items)
    position, = build_positions(merged)
    assert position.quantity is None
    assert position.flags == ["qty_unverified"]
    assert len(position.sources) == 4
    assert needs_check(position)


@pytest.mark.parametrize("reverse", [False, True])
def test_unverified_group_keeps_independent_document_quantity(reverse: bool) -> None:
    """Сохраняются приоритет спецификации и предупреждение по ведомости."""
    unknown = _position(2, None, sheet="Л")
    unknown.flags.append("qty_unverified")
    rows = [_position(1, 12, sheet="Л"), unknown, _position(3, 17)]
    merged, = merge_documents(sum_within(rows[::-1] if reverse else rows, {}))
    position, = build_positions(merged)
    assert position.quantity == 17
    assert position.flags == ["qty_unverified"]
    assert position.quantity_by_source == {"Спецификация.pdf": "17 м"}
    assert len(position.sources) == 3
    assert needs_check(position)


def test_unverified_fallback_uses_whole_independent_group() -> None:
    unknown = _position(2, None, sheet="Л")
    unknown.flags.append("qty_unverified")
    rows = [
        _position(1, 12, sheet="Л"), unknown,
        _position(1, 7, file="Другая.xlsx", sheet="Л"),
        _position(2, 10, file="Другая.xlsx", sheet="Л"),
    ]
    item, = merge_documents(sum_within(rows, {}))
    position, = build_positions(item)
    assert position.quantity == 17
    assert position.flags == ["qty_unverified"]
    assert position.quantity_by_source == {"Другая.xlsx": "17 м"}
    assert "12" in position.note
