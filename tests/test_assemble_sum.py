"""Тесты суммирования одинаковых строк внутри области (:func:`sum_within`)."""

from __future__ import annotations

from copy import deepcopy

from tender.assemble.merge import Item, sum_within
from tender.schema import Position, SourceRef

# Файл таблицы PDF: одна область суммирования на весь документ.
_PDF = "spec.pdf"
# Файл книги ВОР.
_VOR = "vor.xlsx"
# Файл документа DOCX.
_DOCX = "tech.docx"


def _pdf(name: str, quantity: float, unit: str = "м") -> Position:
    """Позиция из таблицы PDF."""
    return Position(
        name=name,
        quantity=quantity,
        unit=unit,
        sources=[SourceRef(file=_PDF, page=1, table=1)],
    )


def _vor(name: str, quantity: float, unit: str = "м", sheet: str = "Лист 1") -> Position:
    """Строка ВОР на листе ``sheet``."""
    return Position(
        name=name,
        quantity=quantity,
        unit=unit,
        sources=[SourceRef(file=_VOR, sheet=sheet, row=1)],
    )


def _docx(name: str, quantity: float, unit: str = "шт", table: int = 1) -> Position:
    """Позиция из таблицы ``table`` документа DOCX."""
    return Position(
        name=name,
        quantity=quantity,
        unit=unit,
        sources=[SourceRef(file=_DOCX, table=table)],
    )


def _text(name: str, quantity: float, unit: str = "шт") -> Position:
    """Позиция без ссылок на источник."""
    return Position(name=name, quantity=quantity, unit=unit)


def _quantities(items: list[Item]) -> list[float | None]:
    """Суммарные количества всех предметов."""
    return [item.members[0].quantity for item in items]


def test_three_rows_of_one_sheet_sum_into_one_item() -> None:
    """Три строки одного материала на листе дают один предмет с суммой количеств."""
    positions = [
        _vor("Кабель ВВГнг 4х2,5", 600.0),
        _vor("Кабель ВВГнг 4х2,5", 2905.0),
        _vor("Кабель ВВГнг 4х2,5", 35.0),
    ]

    items = sum_within(positions, {})

    assert len(items) == 1
    assert items[0].members[0].quantity == 3540.0
    assert len(items[0].rows[0]) == 3


def test_rows_on_different_sheets_get_other_sheets_flag() -> None:
    """Один материал на трёх листах даёт три предмета с пометкой ``other_sheets``."""
    positions = [
        _vor("Кабель ВВГнг 4х2,5", 10.0, sheet="Лист 1"),
        _vor("Кабель ВВГнг 4х2,5", 10.0, sheet="Лист 2"),
        _vor("Кабель ВВГнг 4х2,5", 5.0, sheet="Лист 3"),
    ]

    items = sum_within(positions, {})

    assert len(items) == 3
    for item in items:
        assert "other_sheets" in item.members[0].flags
    assert items[0].members[0].note == (
        "также на листе «Лист 2»: 10 м; также на листе «Лист 3»: 5 м"
    )


def test_linked_vor_rows_join_their_own_items() -> None:
    """Одинаковые строки ВОР одного листа с привязанными чертежами не суммируются."""
    positions = [
        _vor("Металлоконструкция МК-1", 1.0, unit="т", sheet="Лист 1"),
        _vor("Металлоконструкция МК-1", 2.0, unit="т", sheet="Лист 1"),
        Position(
            name="Чертёж МК-1",
            quantity=1.0,
            unit="т",
            sources=[SourceRef(file=_PDF, page=1, table=1, sheet_code="МК-1")],
        ),
        Position(
            name="Чертёж МК-1",
            quantity=2.0,
            unit="т",
            sources=[SourceRef(file=_PDF, page=2, table=1, sheet_code="МК-1")],
        ),
    ]
    links = {2: 0, 3: 1}

    items = sum_within(positions, links)

    assert len(items) == 2
    assert all(len(item.members) == 2 for item in items)
    assert all(len(item.rows) == 2 for item in items)
    assert _quantities(items) == [1.0, 2.0]


def test_other_sheet_note_uses_vor_total_only() -> None:
    """Примечание о другом листе берёт сумму строки ВОР, а не сумму с чертежом."""
    positions = [
        _vor("Кабель ВВГнг 4х2,5", 6.0, sheet="Лист 1"),
        _vor("Кабель ВВГнг 4х2,5", 10.0, sheet="Лист 2"),
        Position(
            name="Чертёж кабеля",
            quantity=4.0,
            unit="м",
            sources=[SourceRef(file=_PDF, page=1, table=1, sheet_code="К1")],
        ),
    ]
    links = {2: 1}

    items = sum_within(positions, links)

    assert len(items) == 2
    assert items[0].members[0].note == "также на листе «Лист 2»: 10 м"
    assert "other_sheets" in items[0].members[0].flags
    assert items[1].members[0].note == "также на листе «Лист 1»: 6 м"
    assert "other_sheets" in items[1].members[0].flags


def test_docx_same_table_is_summed() -> None:
    """Две строки одной таблицы DOCX складываются в один предмет."""
    positions = [_docx("Болт М12", 24.0), _docx("Болт М12", 9.0)]

    items = sum_within(positions, {})

    assert len(items) == 1
    assert items[0].members[0].quantity == 33.0


def test_docx_different_tables_are_not_summed() -> None:
    """Разные таблицы DOCX — разные области суммирования."""
    positions = [_docx("Болт М12", 24.0, table=1), _docx("Болт М12", 9.0, table=2)]

    items = sum_within(positions, {})

    assert len(items) == 2
    assert _quantities(items) == [24.0, 9.0]


def test_pdf_pages_share_one_area() -> None:
    """Страницы одного PDF образуют одну область суммирования."""
    positions = [
        _pdf("Кабель ВВГнг 4х2,5", 100.0),
        _pdf("Кабель ВВГнг 4х2,5", 50.0),
    ]

    items = sum_within(positions, {})

    assert len(items) == 1
    assert items[0].members[0].quantity == 150.0


def test_positions_without_sources_are_not_summed() -> None:
    """Позиции без ссылок не суммируются."""
    positions = [_text("Болт М12", 24.0), _text("Болт М12", 9.0)]

    items = sum_within(positions, {})

    assert len(items) == 2


def test_unknown_quantity_stays_none() -> None:
    """Если количество неизвестно, суммарное количество остаётся ``None``."""
    positions = [_vor("Кабель ВВГнг 4х2,5", None), _vor("Кабель ВВГнг 4х2,5", None)]

    items = sum_within(positions, {})

    assert len(items) == 1
    assert items[0].members[0].quantity is None


def test_inputs_are_not_mutated() -> None:
    """Суммирование не меняет входные позиции и не мутирует их списки."""
    positions = [
        _vor("Кабель ВВГнг 4х2,5", 600.0),
        _vor("Кабель ВВГнг 4х2,5", 2905.0),
        _vor("Кабель ВВГнг 4х2,5", 35.0),
    ]
    snapshot = deepcopy(positions)

    sum_within(positions, {})

    assert positions == snapshot


def test_repeated_call_gives_equal_members() -> None:
    """Повторный вызов даёт те же предметы."""
    positions = [
        _vor("Кабель ВВГнг 4х2,5", 600.0),
        _vor("Кабель ВВГнг 4х2,5", 2905.0),
        _vor("Кабель ВВГнг 4х2,5", 35.0),
    ]

    first = sum_within(positions, {})
    second = sum_within(positions, {})

    assert [item.members for item in first] == [item.members for item in second]
