"""Тесты слияния предметов перечня из разных документов."""

from __future__ import annotations

from pathlib import Path

import pytest

from tender.assemble.merge import Item, _kind, link_by_code, merge_documents, sum_within
from tender.schema import Position, SourceRef


def _vor(file: str, sheet: str, name: str, quantity: float, unit: str) -> Position:
    """Строка ВОР: лист задан в ссылке, поэтому вид источника — ``vor``."""
    return Position(
        name=name,
        quantity=quantity,
        unit=unit,
        sources=[SourceRef(file=file, sheet=sheet)],
    )


def _docx(file: str, name: str, quantity: float, unit: str, table: int | None = 1) -> Position:
    """Позиция из таблицы DOCX или из текста документа."""
    return Position(
        name=name,
        quantity=quantity,
        unit=unit,
        sources=[SourceRef(file=file, table=table)],
    )


def _sheet(file: str, name: str, quantity: float, unit: str, note: str) -> Position:
    """Строка ВОР с примечанием, в котором указан шифр чертежа."""
    return Position(
        name=name,
        quantity=quantity,
        unit=unit,
        note=note,
        sources=[SourceRef(file=file, sheet="1")],
    )


def _drawing(file: str, name: str, quantity: float, unit: str, code: str) -> Position:
    """Чертёж с шифром в ``sheet_code``."""
    return Position(
        name=name,
        quantity=quantity,
        unit=unit,
        sources=[SourceRef(file=file, sheet_code=code)],
    )


def test_vor_joins_docx_with_close_quantity() -> None:
    """Близкие количества разных документов не мешают слиянию."""
    items = sum_within(
        [
            _vor("vor.xlsx", "Л1", "Кабель ВВГнг 4х2,5", 750, "м"),
            _docx("tech.docx", "Кабель ВВГнг 4х2,5", 760, "м"),
        ],
        {},
    )

    merged = merge_documents(items)

    assert len(merged) == 1
    assert [p.quantity for p in merged[0].members] == [760, 750]
    assert len(merged[0].rows) == 2


def test_one_workbook_two_sheets_stay_separate() -> None:
    """Одна книга ВОР не объединяется сама с собой, даже при равных количествах."""
    items = sum_within(
        [
            _vor("vor.xlsx", "Л1", "Кабель ВВГнг 4х2,5", 100, "м"),
            _vor("vor.xlsx", "Л2", "Кабель ВВГнг 4х2,5", 100, "м"),
        ],
        {},
    )

    assert len(merge_documents(items)) == 2


def test_equal_rows_of_one_docx_join_when_quantities_match() -> None:
    """Одинаковые строки разных таблиц одного DOCX сливаются при равных количествах."""
    items = sum_within(
        [
            _docx("tech.docx", "Кабель ВВГнг 4х2,5", 5, "м", table=1),
            _docx("tech.docx", "Кабель ВВГнг 4х2,5", 5, "м", table=2),
        ],
        {},
    )

    assert len(merge_documents(items)) == 1


def test_equal_rows_of_one_docx_stay_separate_when_quantities_differ() -> None:
    """Разные количества в одном DOCX — разные предметы."""
    items = sum_within(
        [
            _docx("tech.docx", "Кабель ВВГнг 4х2,5", 5, "м", table=1),
            _docx("tech.docx", "Кабель ВВГнг 4х2,5", 7, "м", table=2),
        ],
        {},
    )

    assert len(merge_documents(items)) == 2


def test_drawings_linked_to_two_vor_rows_stay_separate() -> None:
    """Чертежи, привязанные к разным строкам ВОР, остаются разными предметами."""
    positions = [
        _drawing("ch.pdf", "Металл", 10, "т", "01"),
        _sheet("vor.xlsx", "Щебень", 10, "м3", "шифр 01"),
        _drawing("ch2.pdf", "Металл", 3, "т", "02"),
        _sheet("vor.xlsx", "Щебень", 3, "м3", "шифр 02"),
    ]
    items = sum_within(positions, link_by_code(positions))

    assert len(items) == 2
    assert len(merge_documents(items)) == 2


def test_different_sizes_stay_separate() -> None:
    """Разные размеры кабеля — разные предметы."""
    items = sum_within(
        [
            _vor("vor.xlsx", "Л1", "Кабель ВВГнг 4х2,5", 100, "м"),
            _docx("tech.docx", "Кабель ВВГнг 4х4", 100, "м"),
        ],
        {},
    )

    assert len(merge_documents(items)) == 2


def test_vor_joins_group_with_matching_quantity() -> None:
    """Строка ВОР добавляется к группе с совпадающим количеством."""
    items = sum_within(
        [
            _docx("tech.docx", "Кабель ВВГнг 4х2,5", 5, "м", table=1),
            _docx("tech.docx", "Кабель ВВГнг 4х2,5", 7, "м", table=2),
            _vor("vor.xlsx", "Л1", "Кабель ВВГнг 4х2,5", 7, "м"),
        ],
        {},
    )

    merged = merge_documents(items)

    assert len(merged) == 2
    with_vor = [item for item in merged if any(_kind(p) == "vor" for p in item.members)]
    assert len(with_vor) == 1
    assert sorted(p.quantity for p in with_vor[0].members) == [7, 7]

    others = [item for item in merged if item is not with_vor[0]]
    assert sorted(p.quantity for p in others[0].members) == [5]


def test_input_items_are_not_changed() -> None:
    """Слияние не мутирует входные предметы и их списки."""
    items = sum_within(
        [
            _vor("vor.xlsx", "Л1", "Кабель ВВГнг 4х2,5", 750, "м"),
            _docx("tech.docx", "Кабель ВВГнг 4х2,5", 760, "м"),
        ],
        {},
    )
    snapshot = [
        ([p.model_copy(deep=True) for p in item.members], [list(row) for row in item.rows])
        for item in items
    ]

    merge_documents(items)

    assert [
        ([p.model_copy(deep=True) for p in item.members], [list(row) for row in item.rows])
        for item in items
    ] == snapshot


def test_positions_without_sources_do_not_break_merge() -> None:
    """Позиции без ссылок не вызывают ошибок при слиянии."""
    bare = Position(name="Кабель ВВГнг 4х2,5", quantity=10, unit="м")
    items = [Item(members=[bare], rows=[[bare]])]

    assert len(merge_documents(items)) == 1


def test_repeated_call_gives_the_same_result() -> None:
    """Повторный вызов даёт тот же результат."""
    items = sum_within(
        [
            _vor("vor.xlsx", "Л1", "Кабель ВВГнг 4х2,5", 750, "м"),
            _docx("tech.docx", "Кабель ВВГнг 4х2,5", 760, "м"),
        ],
        {},
    )

    first = merge_documents(items)
    second = merge_documents(items)

    assert len(first) == len(second) == 1
    assert [p.name for p in first[0].members] == [p.name for p in second[0].members]
    assert [p.quantity for p in first[0].members] == [p.quantity for p in second[0].members]
