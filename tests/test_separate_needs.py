"""Один материал в разделах разных систем — разные потребности (придуманные ведомости)."""

from __future__ import annotations

import pytest

from tender.assemble.cleanup import clean_positions
from tender.assemble.compare import same_item
from tender.assemble.merge import build_positions, merge_documents, sum_within, summary_files
from tender.schema import Position, SourceRef


def _row(file: str, row: int, name: str, quantity: float) -> Position:
    return Position(
        name=name, quantity=quantity, unit="м", sources=[SourceRef(file=file, page=1, table=1, row=row)]
    )


def _document(file: str, *rows: tuple[str, float]) -> list[Position]:
    return [_row(file, number, name, quantity) for number, (name, quantity) in enumerate(rows, start=1)]


_WIRE = "Провод учебный 7х3"
_FIRST = _document("a.pdf", ("Рейка 11", 2), ("Скоба 12", 3), ("Валик 13", 4), (_WIRE, 100))
_SECOND = _document("b.pdf", ("Фреза 21", 5), ("Гайка 22", 6), ("Шплинт 23", 7), (_WIRE, 40))


def _wire(positions: list[Position]) -> dict[float, set[str]]:
    items = merge_documents(sum_within(positions, {}))
    result = [p for item in items for p in build_positions(item) if p.name == _WIRE]
    return {p.quantity: {s.file for s in p.sources} for p in result}


def _copy(positions: list[Position], file: str, start: int) -> list[Position]:
    return [_row(file, start + n, p.name, p.quantity) for n, p in enumerate(positions)]


def test_different_sections_are_separate_needs() -> None:
    """Сводная записка повторяет оба раздела: остаются обе длины, сумма не считается."""
    summary = [*_copy(_FIRST, "c.pdf", 1), *_copy(_SECOND, "c.pdf", 10)]
    positions = [*_FIRST, *_SECOND, *summary]

    assert summary_files(sum_within(positions, {})) == {"c.pdf"}
    assert sorted(_wire(positions)) == [40, 100]


def test_same_quantity_stays_one_position() -> None:
    """Одинаковое количество в двух разделах — повтор, а не вторая потребность."""
    second = [p if p.name != _WIRE else p.model_copy(update={"quantity": 100}) for p in _SECOND]
    assert _wire([*_FIRST, *second]) == {100: {"a.pdf", "b.pdf"}}


def test_summary_with_other_quantity_does_not_add_position() -> None:
    """Сводная записка с другой длиной — противоречие, а не новая потребность."""
    summary = [*_copy(_FIRST[:3], "c.pdf", 1), *_copy(_SECOND[:3], "c.pdf", 10), _row("c.pdf", 20, _WIRE, 95)]
    assert list(_wire([*_FIRST, *_SECOND[:3], *summary])) == [100]


@pytest.mark.parametrize(
    ("left", "right", "same"),
    [("Ф нг(А)-LS 7х3", "Ф нг(А)-FRLS 7х3", False), ("Ф нг(А)-нгLS 7х3", "Ф нг(А)- LS 7х3", True),
     ("Ф 7х3", "Ф нг(А)-FRLS 7х3", True)],
)
def test_fire_class_of_cable(left: str, right: str, same: bool) -> None:
    """Огнестойкое исполнение — другое изделие; не указано — не противоречит."""
    a, b = (_row(file, 1, f"Кабель {name}", 50) for file, name in (("a.pdf", left), ("b.pdf", right)))
    assert bool(same_item(a, b)) is same


def test_outgoing_line_is_not_waste() -> None:
    """«Отходящая линия» — присоединение, «отходы» — отходы."""
    rows = [_row("a.pdf", 1, "Панель отходящих линий", 2), _row("a.pdf", 2, "Отходы бумаги", 3)]
    kept, rejected = clean_positions(rows)
    assert [p.name for p in kept] == ["Панель отходящих линий"]
    assert [r.reason for r in rejected] == ["отходы"]
