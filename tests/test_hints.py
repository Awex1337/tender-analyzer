"""Подсказка к ненайденной позиции книги: какая строка похожа и где она лежит."""

from __future__ import annotations

import pytest

from tender.full_list import FullRow, State
from tender.hints import find_hints
from tender.schema import Category, Position, SourceRef


def _position(name: str, quantity: float | None = 1.0, unit: str | None = "шт", **extra) -> Position:
    return Position(name=name, quantity=quantity, unit=unit, **extra)


def _row(name: str, quantity: float | None = 1.0, unit: str | None = "шт", state=State.LISTED, **extra) -> FullRow:
    return FullRow(_position(name, quantity, unit, **extra), state, "" if state is State.LISTED else "Причина")


# Обычные строки тендера: от них зависит, какие слова редкие.
_COMMON = [
    _row("Кабель силовой ААБл 3х70", 40, "м"),
    _row("Кабель силовой ААБл 3х95", 55, "м"),
    _row("Кабель контрольный КРВГ 4х1", 75, "м"),
    _row("Монтаж светильника", 6, state=State.JOB, category=Category.WORK),
    _row("Монтаж рубильника", 3, state=State.JOB, category=Category.WORK),
    _row("Болт М12", 48),
    _row("Гайка М12", 48),
]


def _hint(gold: Position, *rows: FullRow, extras: tuple[Position, ...] = ()):
    return find_hints([gold], [*_COMMON, *rows], list(extras))[0]


@pytest.mark.parametrize(
    ("state", "category", "where"),
    [
        (State.LISTED, Category.MATERIAL, "Есть в перечне"),
        (State.JOB, Category.WORK, "Есть в работах"),
        (State.JOB, Category.MACHINE, "Есть в машинах"),
        (State.DROPPED, None, "Есть в не вошедших"),
        (State.UNREAD, None, "Есть в не вошедших"),
        (State.JOINED, None, "Есть в повторах"),
    ],
)
def test_where_the_row_lies(state: State, category: Category | None, where: str) -> None:
    row = _row("Прокладка гофры по фасаду", state=state, category=category)
    hint = _hint(_position("Прокладка гофры по фасаду"), row)
    assert hint.row is row
    assert hint.where == where


def test_partial_match_is_only_possible() -> None:
    """Работа в книге, материал в документах: показано как возможное."""
    row = _row("Грунтовка ГФ-77", 12.5, "кг")
    hint = _hint(_position("Нанесение грунтовки ГФ-77 на ограждение", 12.5, "кг"), row)
    assert hint.row is row
    assert hint.where == "Возможно, в перечне"


@pytest.mark.parametrize(
    ("book", "document"),
    [
        ("Двутавр 24, L=3100", "Двут. 24, L=3100"),
        ("Труба 108х4, L=900", "ф108х4, L=900"),
        ("Плита ПД-36", "Плиты сборные ПД-3,6"),
        ("Секция 7 К прямая", "Секция 7К"),
    ],
)
def test_other_spelling(book: str, document: str) -> None:
    row = _row(document)
    assert _hint(_position(book), row).row is row


def test_common_words_prove_nothing() -> None:
    """«Кабель» и «монтаж» есть во многих строках: по ним одним подсказки нет."""
    assert _hint(_position("Монтаж ограждения площадки", 2)) is None
    assert _hint(_position("Кабель волоконный ОКЛ-8", 40, "м"), _row("Кабель", 40, "м")) is None
    assert _hint(_position("Поддон"), _row("Крышка бокового поддона щита управления насосом")) is None


def test_other_size_is_another_product() -> None:
    assert _hint(_position("Кабель силовой ААБл 3х50", 40, "м")) is None


def test_quantity_in_the_name_counts() -> None:
    """Сметчик перевёл штуки в тонны и оставил штуки в названии."""
    rows = [_row("Двутавр Б24", 5), _row("Двутавр Б24", 14)]
    hint = _hint(_position("Двутавр 24, L=350 (14 шт)", 0.4, "т"), *rows)
    assert hint.row is rows[1]


def test_free_row_goes_first() -> None:
    """Из одинаковых строк показана та, что ещё не сошлась с другой позицией книги."""
    taken, free = (
        _row("Хомут стяжной", 5, sources=[SourceRef(file="а.pdf", page=page)]) for page in (1, 2)
    )
    gold = _position("Хомут стяжной", 9)
    hint = _hint(gold, taken, free, extras=(free.position,))
    assert hint.row is free
    assert not hint.taken and hint.comment == ""

    hint = _hint(gold, taken)
    assert hint.taken and hint.comment == "Уже сошлась с другой позицией книги"


def test_order_and_empty_input() -> None:
    row = _row("Хомут стяжной")
    hints = find_hints([_position("Зонт"), _position("Хомут стяжной")], [*_COMMON, row], [])
    assert hints[0] is None and hints[1].row is row
    assert find_hints([_position("Зонт"), _position("—")], [], []) == [None, None]


@pytest.mark.parametrize(
    ("book", "document"),
    [
        ("Насос дренажный погружной с поплавковым выключателем и обратным клапаном 16 А", "25 А"),
        ("Насос дренажный погружной с поплавковым выключателем и обратным клапаном Б24", "С24"),
        ("Насос дренажный погружной с поплавковым выключателем и обратным клапаном", "НД-7"),
        ("Насос дренажный погружной с поплавковым выключателем и обратным клапаном, шланг 5 м", "10 м"),
        ("Насос дренажный погружной, не взрывозащищенный, с поплавковым выключателем", None),
    ],
)
def test_one_number_or_negation_makes_it_only_possible(book: str, document: str | None) -> None:
    """Длинное название отличается одним числом, маркой или отрицанием: это другое изделие."""
    if document is None:
        other = book.replace("не ", "")
    elif document.endswith("7"):
        other = f"{book} {document}"
    else:
        other = " ".join(book.split()[: -len(document.split())]) + f" {document}"
    for gold, row in ((book, other), (other, book)):
        hint = _hint(_position(gold), _row(row))
        assert hint.row.position.name == row
        assert hint.where == "Возможно, в перечне"
        assert _hint(_position(gold), _row(gold)).where == "Есть в перечне"


def test_quantity_repeated_in_the_name_is_not_a_difference() -> None:
    hint = _hint(_position("Хомут стяжной – 9 шт.", 9), _row("Хомут стяжной", 4))
    assert hint.where == "Есть в перечне"
