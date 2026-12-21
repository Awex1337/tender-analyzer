"""Tests for the reference-estimate comparison."""

from __future__ import annotations

import pytest
from rapidfuzz.fuzz import token_set_ratio

from tender.evaluate import _admissible, _match_text, evaluate, report_markdown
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
    """Build a position holding only the fields a test cares about."""
    return Position(name=name, mark=mark, quantity=quantity, unit=unit, category=category)


def _gold(*positions: Position) -> PositionList:
    """Reference estimate built from ``positions``."""
    return PositionList(tender=TENDER, origin="gold", positions=list(positions))


def _pred(*positions: Position) -> PositionList:
    """Prediction built from ``positions``."""
    return PositionList(tender=TENDER, origin="pipeline", positions=list(positions))


def _section_rows(markdown_text: str, title: str) -> list[str]:
    """Return the data rows rendered under ``title`` in a Markdown report."""
    lines = markdown_text.splitlines()
    start = lines.index(f"## {title}")

    section: list[str] = []
    for line in lines[start + 1 :]:
        if line.startswith("## "):
            break
        section.append(line)

    table_rows = [line for line in section if line.startswith("|")]
    # The first two rows are the header and its separator.
    return table_rows[2:]


def test_identical_lists_fully_match() -> None:
    pump = _position(
        "Насос центробежный",
        mark="NSX250B",
        quantity=3,
        unit="шт",
        category=Category.EQUIPMENT,
    )
    cable = _position("Кабель", mark="КВВГЭнг 4х1,5", quantity=120, unit="м")

    report = evaluate(_gold(pump, cable), _pred(pump, cable))

    assert report.matched == 2
    assert report.missed == []
    assert report.extras == []
    assert report.quantity_mismatches == []
    assert report.extra == 0
    assert report.gold_count == 2
    assert report.pred_count == 2
    assert report.recall == pytest.approx(1.0)
    assert report.precision == pytest.approx(1.0)
    assert report.quantity_accuracy == pytest.approx(1.0)
    assert report.unit_accuracy == pytest.approx(1.0)
    assert report.category_accuracy == pytest.approx(1.0)


def test_report_markdown_marks_empty_sections() -> None:
    pump = _position("Насос центробежный", quantity=3, unit="шт")

    markdown_text = report_markdown(evaluate(_gold(pump), _pred(pump)))

    assert "## Не найдено\n\nнет" in markdown_text


def test_unmatched_gold_position_is_reported_as_missed() -> None:
    gold = _gold(
        _position("Насос центробежный", quantity=3, unit="шт"),
        _position("Краска эмаль", quantity=10, unit="кг"),
    )
    pred = _pred(_position("Насос центробежный", quantity=3, unit="шт"))

    report = evaluate(gold, pred)

    assert [position.name for position in report.missed] == ["Краска эмаль"]
    assert report.extras == []
    assert report.recall == pytest.approx(0.5)
    assert report.precision == pytest.approx(1.0)


def test_unmatched_prediction_is_reported_as_extra() -> None:
    gold = _gold(_position("Насос центробежный", quantity=3, unit="шт"))
    pred = _pred(
        _position("Насос центробежный", quantity=3, unit="шт"),
        _position("Шкаф управления ЩУ-1", quantity=1, unit="шт"),
    )

    report = evaluate(gold, pred)

    assert [position.name for position in report.extras] == ["Шкаф управления ЩУ-1"]
    assert report.extra == 1
    assert report.recall == pytest.approx(1.0)
    assert report.precision == pytest.approx(0.5)


def test_positions_with_clashing_numbers_are_not_matched() -> None:
    gold = _gold(_position("Кабель", mark="КВВГЭнг 4х1,5", quantity=120))
    pred = _pred(_position("Кабель", mark="КВВГЭнг 4х2,5", quantity=120))

    report = evaluate(gold, pred)

    # The names are nearly identical, but the cable sizes contradict each other.
    assert report.matched == 0
    assert [position.name for position in report.missed] == ["Кабель"]
    assert [position.name for position in report.extras] == ["Кабель"]


def test_different_quantities_are_reported() -> None:
    gold = _gold(_position("Краска эмаль", quantity=10, unit="кг"))
    pred = _pred(_position("Краска эмаль", quantity=25, unit="кг"))

    report = evaluate(gold, pred)

    assert report.matched == 1
    assert report.recall == pytest.approx(1.0)
    assert report.quantity_accuracy == 0.0
    assert len(report.quantity_mismatches) == 1

    mismatch = report.quantity_mismatches[0]
    assert mismatch.gold.name == "Краска эмаль"
    assert mismatch.pred.quantity == 25


def test_a_single_prediction_covers_only_one_gold_position() -> None:
    gold = _gold(
        _position("Краска эмаль", quantity=10, unit="кг"),
        _position("Краска эмаль", quantity=25, unit="кг"),
    )
    pred = _pred(_position("Краска эмаль", quantity=10, unit="кг"))

    report = evaluate(gold, pred)

    assert report.matched == 1
    assert [position.quantity for position in report.missed] == [25.0]


def test_repeated_prediction_positions_are_counted_as_duplicates() -> None:
    gold = _gold(_position("Краска эмаль", quantity=10, unit="кг"))
    pred = _pred(
        _position("Краска эмаль", quantity=10, unit="кг"),
        _position("Краска эмаль", quantity=10, unit="кг"),
    )

    report = evaluate(gold, pred)

    assert report.matched == 1
    assert report.pred_duplicates == 2


def test_execution_class_in_mark_does_not_block_matching() -> None:
    gold = _gold(
        _position("Кабель контрольный", mark="КВВГЭнг(А)-LS 4х1,5", quantity=120, unit="м")
    )
    pred = _pred(
        _position("Кабель контрольный", mark="КВВГЭнг-LS 4x1,5", quantity=120, unit="м")
    )

    report = evaluate(gold, pred)

    assert report.matched == 1
    assert report.extras == []


def test_letter_o_next_to_a_digit_matches_zero() -> None:
    gold = _gold(_position("Опорная рама 0-1", quantity=4, unit="шт"))
    pred = _pred(_position("Опорная рама О-1, горячий цинк", quantity=4, unit="шт"))

    report = evaluate(gold, pred)

    assert report.matched == 1
    assert report.extras == []


def test_latin_o_next_to_a_dash_matches_zero() -> None:
    gold = _gold(_position("Опорная рама 0-1", quantity=4, unit="шт"))
    pred = _pred(_position("Опорная рама O-1", quantity=4, unit="шт"))

    report = evaluate(gold, pred)

    assert report.matched == 1
    assert report.extras == []


def test_letter_o_glued_to_a_digit_matches_zero() -> None:
    gold = _gold(_position("Профиль 01", quantity=6, unit="м"))
    pred = _pred(_position("Профиль о1", quantity=6, unit="м"))

    report = evaluate(gold, pred)

    assert report.matched == 1
    assert report.extras == []


def test_cable_size_with_a_comma_is_not_a_size_without_it() -> None:
    gold = _gold(_position("Кабель", mark="КВВГЭнг-LS 4х2,5", quantity=120, unit="м"))
    pred = _pred(_position("Кабель", mark="КВВГЭнг-LS 4х25", quantity=120, unit="м"))

    report = evaluate(gold, pred)

    assert report.matched == 0
    assert [position.name for position in report.extras] == ["Кабель"]


def test_mojibake_in_reference_and_result_is_matched() -> None:
    """Кракозябры («длиíой») не мешают сопоставлению эталона и результата."""
    gold = _position(
        "Узел 2 Л . Прямой участок длиíой 2,0 м шириíой 0,5 м",
        mark="4.407-268.2, в. 2",
        quantity=1,
        unit="м",
    )
    pred = _position(
        "Узел 2Л. Прямой участок длиной 2,0 м шириной 0,5 м",
        mark="4.407-268.2, в. 2",
        quantity=1,
        unit="м",
    )

    gold_text = _match_text(gold)
    pred_text = _match_text(pred)

    # Починка кракозябры применяется к обеим сторонам сопоставления.
    assert "длиной" in gold_text
    assert "шириной" in gold_text
    assert "длиной" in pred_text
    assert "шириной" in pred_text

    # Пунктуация в _match_text не нормализуется («2 л .» и «2л.»), поэтому сравниваем
    # пары по близости: без починки кракозябры score был бы заметно ниже порога.
    score = token_set_ratio(gold_text, pred_text)
    assert score >= 80.0

    # Существующая точка входа для проверки допустимости пары тоже её принимает.
    assert _admissible(score, 80.0, gold_text, pred_text)


def test_report_markdown_folds_long_sections() -> None:
    gold = _gold(*[_position(f"Краска эмаль {i}", quantity=i) for i in range(1, 36)])

    report = evaluate(gold, _pred())
    markdown_text = report_markdown(report)

    assert len(report.missed) == 35
    # Only the first 30 rows are listed; the rest is folded into one line.
    assert len(_section_rows(markdown_text, "Не найдено")) == 30
    assert "...и ещё 5" in markdown_text


def test_subset_names_are_not_duplicates_and_report_has_no_none():
    """«Кабель» and «Кабель ВВГ 3х2,5» are different positions; a missing mark is not printed as None."""
    from tender.evaluate import evaluate, report_markdown
    from tender.schema import Position, PositionList

    gold = PositionList(tender="t", origin="gold", positions=[Position(name="Шкаф ШЭ", quantity=1, unit="шт")])
    pred = PositionList(tender="t", origin="pipeline", positions=[
        Position(name="Кабель", quantity=1, unit="шт"),
        Position(name="Кабель ВВГ 3х2,5", quantity=1, unit="шт"),
    ])
    report = evaluate(gold, pred)
    assert report.pred_duplicates == 0
    assert "None" not in report_markdown(report)
