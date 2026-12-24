"""Сверка с точностью до падежа и опечатки (придуманные названия)."""

from __future__ import annotations

import pytest

from tender.evaluate import _name_without_quantity, evaluate, report_markdown
from tender.schema import Position, PositionList
from tender.word_match import compare_names, is_typo, same_word, split_name


def _row(name: str, quantity: float | None = 3, unit: str | None = "шт", **extra: str) -> Position:
    return Position(name=name, quantity=quantity, unit=unit, **extra)


def _report(gold: list[Position], pred: list[Position]):
    return evaluate(
        PositionList(tender="t", origin="gold", positions=gold),
        PositionList(tender="t", origin="pipeline", positions=pred),
    )


def _names_match(left: str, right: str) -> bool:
    return compare_names(split_name(left), split_name(right)) is not None


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("лоток", "лотками"),
        ("крышка", "крышек"),
        ("учебная", "учебных"),
        ("разъем", "разъемов"),
        ("панель", "панелью"),
        ("держатели", "держателя"),
    ],
)
def test_same_word_in_other_case(left: str, right: str) -> None:
    assert same_word(left, right)


@pytest.mark.parametrize(
    ("left", "right"),
    [("труба", "трубка"), ("плита", "плитка"), ("медь", "медный"), ("полоса", "полоска")],
)
def test_related_words_are_not_the_same(left: str, right: str) -> None:
    assert not same_word(left, right)


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("расширитель", "расширитиль"),
        ("расширитель", "расшиирителя"),
        ("расширитель", "расшритель"),
        ("расширитель", "расширтиель"),
        ("электрический", "элетрического"),
    ],
)
def test_typo_is_forgiven(left: str, right: str) -> None:
    assert is_typo(left, right) and is_typo(right, left)


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("вводной", "выводной"),
        ("входной", "выходной"),
        ("полоса", "полоска"),
        ("короба", "коробка"),
        ("трубой", "трубка"),
        ("щит", "щиты"),
        ("правый", "левый"),
    ],
)
def test_other_word_is_not_a_typo(left: str, right: str) -> None:
    assert not is_typo(left, right) and not is_typo(right, left)


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("Провод учебный УЧП 5х4", "Провода учебного УЧП 5х10"),
        ("Провод учебный УЧП 5х4", "Провода учебного УЧР 5х4"),
        ("Провод учебный УЧП 5х2,5", "Провода учебного УЧП 5х25"),
        ("Провод учебный УЧПнг(А)-LS 5х4", "Провода учебного УЧПнг(А)-FRLS 5х4"),
        ("Стойка учебная 110 кВ", "Стойки учебные 35 кВ"),
        ("Стойка учебная 12 В", "Стойки учебные 12 А"),
        ("Стойка учебная тип А", "Стойки учебные тип Б"),
        ("Стойка учебная У-7", "Стойки учебные П-7"),
        ("Стойка учебная", "Стойки учебные У-7"),
        ("Стойка с крышкой", "Стойки без крышки"),
        ("Стойка горючая", "Стойки не горючие"),
    ],
)
def test_marks_sizes_and_numbers_are_exact(left: str, right: str) -> None:
    assert not _names_match(left, right)
    assert not _names_match(right, left)


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("Провод учебный УЧП 5 x 2,5", "Провода учебного УЧП 5х2.5"),
        ("Стойка учебная 110 кВ", "Стойки учебные 110кВ"),
        ("Лоток «Учебный», 7 мм²", "Лотки учебные 7мм2"),
    ],
)
def test_spelling_of_codes_does_not_matter(left: str, right: str) -> None:
    assert _names_match(left, right)


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("Щит учебный двухстворча-тый", "Щиты учебные двух створчатые"),
        ("Щит учебный двухстворчатый", "Щиты учебные двух-створчатые"),
        ("Щит негорючий", "Щиты не горючие"),
        ("Щит оптико-учебный", "Щиты оптико-учебные"),
    ],
)
def test_word_torn_by_hyphen_or_space(left: str, right: str) -> None:
    assert _names_match(left, right) and _names_match(right, left)


def test_neighbour_words_are_not_glued() -> None:
    assert not _names_match("Щит малый угловой", "Щит малый складной")


def test_other_case_is_enough_without_quantity() -> None:
    """Те же слова в другом числе и порядке: количество показывается как расхождение."""
    report = _report([_row("Лоток малый угловой", 3)], [_row("Угловых малых лотков", 5)])
    assert (report.matched, len(report.word_pairs)) == (1, 1)
    assert report.quantity_accuracy == 0.0


def test_typo_needs_the_same_quantity_and_unit() -> None:
    gold = [_row("Заслонка угловая", 3)]
    typo = "Малых складных угловых заслноки"
    assert len(_report(gold, [_row(typo, 3)]).word_pairs) == 1
    assert _report(gold, [_row(typo, 5)]).matched == 0
    assert _report(gold, [_row(typo, 3, "м")]).matched == 0


def test_extra_words_need_the_same_quantity() -> None:
    gold = [_row("Лоток угловой", 3)]
    longer = "Малые угловые лотки складные"
    assert _report(gold, [_row(longer, 3)]).matched == 1
    assert _report(gold, [_row(longer, 5)]).matched == 0
    assert _report(gold, [_row(longer, 3, "м")]).matched == 0


def test_one_common_word_proves_nothing() -> None:
    assert _report([_row("Лоток")], [_row("Лотками")]).word_pairs == []


def test_exact_name_goes_first() -> None:
    """Точная пара не уступает место похожей."""
    gold = [_row("Лоток малый угловой", 3)]
    report = _report(gold, [_row("Угловых малых лотков", 3), _row("Лоток малый угловой", 9)])
    assert report.matched == 1
    assert report.word_pairs == []


def test_report_lists_every_word_pair() -> None:
    report = _report([_row("Лоток малый угловой", 3)], [_row("Угловых малых лотков", 3)])
    text = report_markdown(report)
    assert "Сошлись с точностью до падежа и опечатки" in text
    assert "| Лоток малый угловой | Угловых малых лотков | 3 | 3 |" in text


@pytest.mark.parametrize(
    ("name", "quantity", "unit", "expected"),
    [
        ("Лоток угловой – 2 шт.", 2, "шт", "Лоток угловой"),
        ("Лоток угловой - 2шт", 2, "шт.", "Лоток угловой"),
        ("Лоток угловой (2 шт)", 2, "шт", "Лоток угловой"),
        ("Лоток угловой УЛ-7, 2 к-т.", 2, "компл", "Лоток угловой УЛ-7,"),
        ("Шнур учебный – 7,5 м", 7.5, "м", "Шнур учебный"),
    ],
)
def test_quantity_at_the_end_is_not_the_name(
    name: str, quantity: float, unit: str, expected: str
) -> None:
    assert _name_without_quantity(_row(name, quantity, unit)) == expected


@pytest.mark.parametrize(
    ("name", "quantity", "unit"),
    [
        ("Лоток угловой – 2 шт.", 3, "шт"),  # другое число
        ("Лоток угловой – 2 шт.", 2, "м"),  # другая единица
        ("Лоток угловой – 2 шт.", None, "шт"),
        ("Лоток угловой – 2 шт.", 2, None),
        ("Лоток – 2 шт. угловой", 2, "шт"),  # не в конце
        ("Реле учебное 24 В", 24, "шт"),
        ("Автомат учебный 100 А", 100, "шт"),
        ("Лоток угловой УЛ-2", 2, "шт"),
        ("Лист учебный 2 х 5 м", 5, "м"),
        ("Лист учебный 0 , 5 м", 5, "м"),
        ("Шнур учебный 1,5 м", 5, "м"),
        ("2 шт.", 2, "шт"),
    ],
)
def test_other_numbers_stay_in_the_name(name: str, quantity: float | None, unit: str | None) -> None:
    assert _name_without_quantity(_row(name, quantity, unit)) == name


def test_position_with_quantity_in_the_name_is_matched() -> None:
    gold = _row("Лотки малые угловые УЛ – 2 шт.", 2)
    pred = _row("Угловой лоток малый для учебных щитов УЛ", 2)
    assert len(_report([gold], [pred]).word_pairs) == 1
    assert _report([gold.model_copy(update={"quantity": 3.0})], [pred]).matched == 0
