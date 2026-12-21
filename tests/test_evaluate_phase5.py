"""Проверка допустимости пар, метрик покрытия и полного отчёта сверки."""

from __future__ import annotations

import pytest

from tender.evaluate import evaluate, report_markdown
from tender.schema import Category, Position, PositionList

TENDER = "Тендер № 42"


def _position(
    name: str,
    *,
    mark: str | None = None,
    quantity: float | None = None,
    unit: str | None = None,
    category: Category | None = None,
) -> Position:
    """Позиция, в которой заполнены только поля, важные тесту."""
    return Position(name=name, mark=mark, quantity=quantity, unit=unit, category=category)


def _gold(*positions: Position) -> PositionList:
    """Эталонная смета из ``positions``."""
    return PositionList(tender=TENDER, origin="gold", positions=list(positions))


def _pred(*positions: Position) -> PositionList:
    """Результат из ``positions``."""
    return PositionList(tender=TENDER, origin="pipeline", positions=list(positions))


def test_short_mark_does_not_steal_the_longer_name() -> None:
    """«АБ» не должно перетягивать на себя позицию с полным наименованием."""
    gold = _gold(_position("Термодатчик на стеллаже АБ", quantity=2, unit="шт"))
    pred = _pred(
        _position("АБ", quantity=118, unit="шт"),
        _position("Термодатчик на стеллаже АБ", quantity=2, unit="шт"),
    )

    report = evaluate(gold, pred)

    assert report.matched == 1
    assert report.missed == []
    assert report.extras == [_position("АБ", quantity=118, unit="шт")]


def test_space_inside_a_grading_is_not_a_difference() -> None:
    gold = _gold(_position("Щебень фр.20-40", quantity=12, unit="м3"))
    pred = _pred(_position("Щебень фр. 20-40", quantity=12, unit="м3"))

    report = evaluate(gold, pred)

    assert report.matched == 1
    assert report.quantity_mismatches == []


def test_glued_node_number_is_matched() -> None:
    gold = _gold(_position("Узел 7 Б . Поворот лотка", quantity=4, unit="шт"))
    pred = _pred(_position("Узел 7Б. Поворот лотка", quantity=4, unit="шт"))

    report = evaluate(gold, pred)

    assert report.matched == 1
    assert report.extras == []


def test_extra_series_in_the_result_does_not_block_matching() -> None:
    gold = _gold(_position("Брус БР-44", quantity=8, unit="м3"))
    pred = _pred(_position("Брус БР-44 Серия 1.234-5 вып. 1", quantity=8, unit="м3"))

    report = evaluate(gold, pred)

    assert report.matched == 1
    assert report.extras == []


def test_dropped_words_are_matched_when_numbers_agree() -> None:
    gold = _gold(_position("Металл оцинкованный для опорной рамы Р-1", quantity=3, unit="т"))
    pred = _pred(_position("Металл для: Опорная рама Р-1", quantity=3, unit="т"))

    report = evaluate(gold, pred)

    assert report.matched == 1
    assert report.extras == []


def test_different_marks_are_not_matched() -> None:
    gold = _gold(_position("Клеммы проходные АВТ 2,5", quantity=100, unit="шт"))
    pred = _pred(_position("Клемма проходная ВДУ 2,5", quantity=100, unit="шт"))

    report = evaluate(gold, pred)

    assert report.matched == 0
    assert [position.name for position in report.missed] == ["Клеммы проходные АВТ 2,5"]
    assert [position.name for position in report.extras] == ["Клемма проходная ВДУ 2,5"]


def test_different_mark_letters_are_not_matched() -> None:
    """«БР-44» и «КД-44» — разные марки, хотя цифры и количество совпадают."""
    gold = _gold(_position("Брус БР-44", quantity=8, unit="м3"))
    pred = _pred(_position("Брус КД-44", quantity=8, unit="м3"))

    report = evaluate(gold, pred)

    assert report.matched == 0
    assert [position.name for position in report.missed] == ["Брус БР-44"]
    assert [position.name for position in report.extras] == ["Брус КД-44"]


def test_cable_size_with_a_comma_is_not_a_size_without_it() -> None:
    gold = _gold(_position("Кабель 4х2,5", quantity=120, unit="м"))
    pred = _pred(_position("Кабель 4х25", quantity=120, unit="м"))

    report = evaluate(gold, pred)

    assert report.matched == 0
    assert [position.name for position in report.extras] == ["Кабель 4х25"]


def test_different_frame_number_is_not_matched() -> None:
    gold = _gold(_position("Опорная рама Р-1", quantity=4, unit="шт"))
    pred = _pred(_position("Р-2", quantity=4, unit="шт"))

    report = evaluate(gold, pred)

    assert report.matched == 0
    assert [position.name for position in report.missed] == ["Опорная рама Р-1"]
    assert [position.name for position in report.extras] == ["Р-2"]


def test_missing_category_is_an_accuracy_error_and_zero_coverage() -> None:
    gold = _gold(
        _position("Насос центробежный", quantity=3, unit="шт", category=Category.EQUIPMENT)
    )
    pred = _pred(_position("Насос центробежный", quantity=3, unit="шт"))

    report = evaluate(gold, pred)

    assert report.matched == 1
    assert report.category_accuracy == 0.0
    assert report.category_coverage == 0.0
    assert report.unit_accuracy == pytest.approx(1.0)
    assert report.unit_coverage == pytest.approx(1.0)


def test_report_markdown_can_render_every_row() -> None:
    gold = _gold(*[_position(f"Краска эмаль {i}", quantity=i) for i in range(1, 36)])

    report = evaluate(gold, _pred())
    truncated = report_markdown(report)
    full = report_markdown(report, max_rows=None)

    assert len(report.missed) == 35
    assert "...и ещё 5" in truncated
    assert "...и ещё" not in full
    assert full.count("| Краска эмаль") == 35
    assert "Заполнено единиц" in full
    assert "Заполнено категорий" in full
