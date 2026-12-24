"""Строки с единицей и количеством на листе и пропуски в нумерации."""

from __future__ import annotations

import pytest

from tender.extract.numbering import Numbering, label_of
from tender.pdf.layout import PageLayout, Rule, Word
from tender.pdf.quantity_rows import SheetRow, is_quantity_row, is_unit, quantity_rows, uncovered

_BORDERS = (20.0, 60.0, 300.0, 350.0, 400.0)


def _words(cells: list[str], top: float, lefts: tuple[float, ...] = _BORDERS) -> list[Word]:
    """Слова строки: каждая ячейка начинается у своей границы."""
    words = []
    for left, cell in zip(lefts, cells):
        x = left + 3
        for text in cell.split():
            words.append(Word(text=text, x0=x, x1=x + 5 * len(text), top=top, bottom=top + 9))
            x += 5 * len(text) + 3
    return words


def _layout(rows: list[list[str]], *, ruled: bool, lines: list[Rule] | None = None) -> PageLayout:
    """Лист со строками высотой 20 pt."""
    words = [word for number, row in enumerate(rows) for word in _words(row, 100 + 20 * number + 5)]
    bottom = 100 + 20 * len(rows)
    h_rules, v_rules = list(lines or []), []
    if ruled:
        h_rules += [
            Rule(x0=_BORDERS[0], x1=_BORDERS[-1], top=100 + 20 * n, bottom=100 + 20 * n)
            for n in range(len(rows) + 1)
        ]
        v_rules = [Rule(x0=x, x1=x, top=100, bottom=bottom) for x in _BORDERS]
    return PageLayout(number=1, width=595, height=842, words=words, h_rules=h_rules, v_rules=v_rules)


@pytest.mark.parametrize("text", ["шт.", "м", "м 2", "M", "компл.", "м2 / кг", "п.м."])
def test_unit(text: str) -> None:
    assert is_unit(text)


@pytest.mark.parametrize("text", ["", "блок", "лист 3", "А", "штора"])
def test_not_unit(text: str) -> None:
    assert not is_unit(text)


@pytest.mark.parametrize(
    "cells",
    [
        ["1", "Полка", "шт.", "4"],
        ["1", "Полка", "4", "шт."],
        ["Краска серая", "м2 / кг", "12 / 1,5"],
        ["1", "Полка", "4 шт."],
    ],
)
def test_quantity_row(cells: list[str]) -> None:
    assert is_quantity_row(cells)


@pytest.mark.parametrize(
    "cells",
    [
        ["1", "шт.", "4"],  # названия нет
        ["1", "Полка", "шт.", ""],  # количества нет
        ["4", "шт.", "Полка"],  # слева номер строки, а не количество
        ["Полка", "масса 1 п.м 0,3 кг"],
    ],
)
def test_not_quantity_row(cells: list[str]) -> None:
    assert not is_quantity_row(cells)


def test_ruled_rows_found_without_header() -> None:
    """Таблица без шапки: строка берётся целиком между линиями."""
    layout = _layout([["1", "Полка навесная", "шт.", "4"], ["2", "Раздел", "", ""]], ruled=True)

    assert [row.text for row in quantity_rows(layout)] == ["1 | Полка навесная | шт. | 4"]


def test_highlight_does_not_cut_row() -> None:
    """Короткие линии закрашенного слова строку таблицы не делят."""
    short = [Rule(x0=62, x1=130, top=112, bottom=112)]
    layout = _layout([["1", "Полка навесная", "шт.", "4"]], ruled=True, lines=short)

    assert [row.text for row in quantity_rows(layout)] == ["1 | Полка навесная | шт. | 4"]


def test_rows_without_lines_need_aligned_units() -> None:
    """Без линий единицы трёх строк стоят друг под другом; одиночное «шт.» — просто текст."""
    rows = [["1", "Полка", "шт.", "4"], ["2", "Скоба", "шт.", "8"], ["3", "Петля", "шт.", "2"]]

    assert len(quantity_rows(_layout(rows, ruled=False))) == 3
    assert quantity_rows(_layout(rows[:1], ruled=False)) == []


def test_similar_row_does_not_cover_lost_one() -> None:
    """Прочитанная строка закрывает одну строку листа, а не все похожие."""
    rows = [
        SheetRow("Провод гибкий марки ПГ 2х4 | м | 10", 1.0),
        SheetRow("Провод гибкий марки ПГ 2х6 | м | 15", 2.0),
    ]

    assert uncovered(rows, ["Провод гибкий марки ПГ 2х4 м 10"]) == [rows[1]]
    assert uncovered(rows, ["Провод гибкий марки ПГ 2х4 м 10 Провод гибкий марки ПГ 2х6 м 15"]) == []


def test_repeated_row_is_lost_separately() -> None:
    """Та же позиция в двух таблицах листа: прочитана одна, вторая не учтена."""
    rows = [SheetRow("5 | Полка навесная | шт. | 1", 1.0), SheetRow("6 | Полка навесная | шт. | 1", 9.0)]

    assert len(uncovered(rows, ["5 Полка навесная шт. 1"])) == 1


def _gaps(labels: list[str]) -> list[tuple[str, ...]]:
    numbering = Numbering()
    for label in labels:
        numbering.row(label)
    return [gap.missing for gap in numbering.gaps]


@pytest.mark.parametrize(
    ("labels", "missing"),
    [
        (["1", "2", "3"], []),
        (["4", "6"], [("5",)]),
        (["4.", "7."], [("5", "6")]),
        (["1.1", "1.2", "1.4"], [("1.3",)]),
        (["1", "1.1", "2", "2.1", "2.3"], [("2.2",)]),
        (["4", "", "6"], []),  # заголовок без номера занял номер
        (["17", "18"], []),  # таблица начата на листе, который не читается
        (["3", "900"], []),  # это не номер строки
        (["5", "1", "2"], []),  # новый раздел начал счёт сначала
        (["4", "4", "5"], []),
    ],
)
def test_gaps(labels: list[str], missing: list[tuple[str, ...]]) -> None:
    assert _gaps(labels) == missing


def test_restart_forgets_previous_table() -> None:
    numbering = Numbering()
    numbering.row("3")
    numbering.restart()
    numbering.row("9")
    assert numbering.gaps == []


@pytest.mark.parametrize(("text", "label"), [("5.4.", (5, 4)), ("А1", None), ("1.0", None), ("", None)])
def test_label(text: str, label: tuple[int, ...] | None) -> None:
    assert label_of(text) == label
