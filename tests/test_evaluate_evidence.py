"""Вторая ступень сверки: названия разные, количество и материал одни (придуманные строки)."""

from __future__ import annotations

import pytest

from tender.evaluate import evaluate
from tender.schema import Position, PositionList


def _list(positions: list[Position]) -> PositionList:
    return PositionList(tender="t", origin="pipeline", positions=positions)


def _matched(gold: Position, pred: Position) -> tuple[int, int]:
    report = evaluate(_list([gold]), _list([pred]))
    return report.matched, report.matched_by_quantity


def _row(name: str, quantity: float | None, unit: str = "кг", **extra: str) -> Position:
    return Position(name=name, quantity=quantity, unit=unit, **extra)


_WORK = "Покрытие деревянных щитов учебных стендов олифой за два раза"


def test_work_and_material_with_same_quantity() -> None:
    """В книге работа, в документе материал."""
    assert _matched(_row(_WORK, 7.35), _row("Олифой покрыть", 7.35)) == (1, 1)


@pytest.mark.parametrize(
    "pred",
    [
        _row("Олифой покрыть", 7.9),  # другое количество
        _row("Олифой покрыть", 7.35, "м"),  # другая единица
        _row("Гвозди строительные", 7.35),  # другой материал
        _row("Олифой покрыть", None),
    ],
)
def test_no_match_without_evidence(pred: Position) -> None:
    assert _matched(_row(_WORK, 7.35), pred) == (0, 0)


def test_small_whole_quantity_proves_nothing() -> None:
    """«2 шт» есть у многих позиций."""
    gold = _row("Монтаж расширителя учебного на две зоны", 2, "шт")
    assert _matched(gold, _row("Оповещатель учебный", 2, "шт")) == (0, 0)


def test_sizes_and_fire_class_must_not_clash() -> None:
    gold = _row("Провод учебный медный силовой ФФФнг(А)-LS 7х3ок-660", 145, "м")
    name = "Провод с жилами из меди, с изоляцией из учебного пластиката и оболочкой, силовой"
    assert _matched(gold, _row(name, 145, "м", mark="ФФФнг(А)-LS 7х3")) [0] == 1
    assert _matched(gold, _row(name, 145, "м", mark="ФФФнг(А)-LS 7х9")) == (0, 0)
    assert _matched(gold, _row(name, 145, "м", mark="ФФФнг(А)-FRLS 7х3")) == (0, 0)


def test_quantity_in_other_unit_from_note() -> None:
    """Книга считает в килограммах, документ — в метрах и килограммах."""
    pred = _row("Полоса стальная 7х90", 120, "м", note="то же количество: 95.5 кг")
    report = evaluate(
        _list([_row("Устройство контура из полосы 7х90 мм", 95.5)]),
        _list([pred]),
    )
    assert report.matched == 1
    assert report.quantity_accuracy == 1.0


def test_mark_in_characteristics() -> None:
    """Марка стоит в характеристиках, название общее."""
    pred = _row("Провод", 318.4, "м", characteristics="ФФл 3*90-7 или эквивалент")
    assert _matched(_row("ФФл 3*90-7", 318.4, "м"), pred) == (1, 1)


def test_name_in_characteristics_with_small_quantity() -> None:
    """Точное название в характеристиках доказывает пару и при «4 шт»."""
    text = "Концевая учебная муфта 7УЧ-3, или эквивалент"
    pred = _row("Муфта концевая, наружная установка", 4, "шт", characteristics=text)
    assert _matched(_row(text, 4, "шт"), pred)[0] == 1
    assert _matched(_row("Кронштейн учебный настенный 7УЧ-3", 4, "шт"), pred) == (0, 0)
