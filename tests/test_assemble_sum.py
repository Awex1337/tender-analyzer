"""Тесты связи по шифру и сложения строк внутри области."""

from __future__ import annotations

from pathlib import Path

import pytest

from tender.assemble.compare import compare_text, sum_key
from tender.assemble.merge import Item, link_by_code, source_rank, sum_within
from tender.schema import Position, SourceRef


def vor(
    name: str,
    *,
    sheet: str = "Лист 1",
    quantity: float | None = 1.0,
    unit: str | None = "шт",
    sheet_code: str | None = None,
    note: str | None = None,
    section: str | None = None,
    **kwargs: object,
) -> Position:
    """Строка книги VOR."""
    return Position(
        name=name,
        quantity=quantity,
        unit=unit,
        sheet_code=sheet_code,
        note=note,
        section=section,
        sources=[SourceRef(file="vor.xlsx", sheet=sheet)],
        **kwargs,  # type: ignore[arg-type]
    )


def drawing(
    name: str,
    *,
    sheet_code: str | None = None,
    quantity: float | None = 1.0,
    unit: str | None = "шт",
    file: str = "TECH/1.docx",
    table: int | None = 1,
    page: int | None = None,
    **kwargs: object,
) -> Position:
    """Позиция чертежа: таблица DOCX или страница PDF."""
    return Position(
        name=name,
        quantity=quantity,
        unit=unit,
        sheet_code=sheet_code,
        sources=[SourceRef(file=file, table=table, page=page)],
        **kwargs,  # type: ignore[arg-type]
    )


def questionnaire(
    name: str,
    *,
    sheet_code: str | None = None,
    quantity: float | None = 1.0,
    unit: str | None = "шт",
    **kwargs: object,
) -> Position:
    """Позиция опросного листа: страница без таблицы."""
    return Position(
        name=name,
        quantity=quantity,
        unit=unit,
        sheet_code=sheet_code,
        sources=[SourceRef(file="TZ/opros.docx", page=3)],
        **kwargs,  # type: ignore[arg-type]
    )


def text_only(name: str, quantity: float | None = 1.0, unit: str | None = "шт") -> Position:
    """Позиция без источников."""
    return Position(name=name, quantity=quantity, unit=unit)


def test_source_rank_by_source_kind() -> None:
    """Ранги источников: DOCX-таблица, PDF-таблица, VOR, опросный лист, DOCX-текст."""
    assert source_rank(drawing("Кабель", table=2)) == 1
    assert source_rank(drawing("Кабель", file="a.pdf", table=2, page=4)) == 2
    assert source_rank(vor("Кабель")) == 3
    assert source_rank(questionnaire("Кабель")) == 4
    assert source_rank(text_only("Кабель")) == 5


def test_source_rank_ocr_penalty() -> None:
    """Распознанный скан добавляет к рангу 10."""
    scanned = drawing("Кабель", file="scan.pdf", table=2, page=4)
    scanned.sources[0].ocr = True
    assert source_rank(scanned) == 12

    scanned_vor = vor("Кабель")
    scanned_vor.sources[0].ocr = True
    assert source_rank(scanned_vor) == 13


def test_source_rank_empty_sources() -> None:
    """Позиция без источников не падает и остаётся в своей области."""
    assert source_rank(text_only("Кабель")) == 5
    positions = [text_only("Кабель"), text_only("Кабель")]
    assert link_by_code(positions) == {}
    items = sum_within(positions, {})
    assert len(items) == 2
    assert items[0].rows[0] is not items[1].rows[0]


def test_three_rows_one_sheet_summed() -> None:
    """Три одинаковые строки одного листа VOR — один предмет с суммой."""
    positions = [vor("Кабель ВВГнг(А)-3х2,5", quantity=10.0, unit="м") for _ in range(3)]

    items = sum_within(positions, link_by_code(positions))

    assert len(items) == 1
    assert items[0].members[0].quantity == 30.0
    assert len(items[0].rows[0]) == 3
    assert items[0].rows[0] == positions


def test_same_rows_three_sheets_three_items() -> None:
    """Одни и те же строки на трёх листах — три предмета с пометкой о дублях."""
    positions = [
        vor("Кабель ВВГнг(А)-3х2,5", sheet=f"Лист {n}", quantity=5.0, unit="м")
        for n in (1, 2, 3)
    ]

    items = sum_within(positions, link_by_code(positions))

    assert len(items) == 3
    assert all(item.other_sheets for item in items)
    assert all(item.members[0].quantity == 5.0 for item in items)
    assert "также на листе «Лист 1»: 5 м" in items[1].members[0].note
    assert "также на листе «Лист 1»: 5 м" in items[2].members[0].note


def test_link_by_sheet_code() -> None:
    """Позиция чертежа связывается со строкой VOR по шифру, количество совпадает."""
    positions = [
        vor("Стеллаж СБ-50", sheet_code="АБ-12-ОЛ1", quantity=4.0, unit="шт"),
        drawing("Стеллаж СБ-50", sheet_code="АБ-12-ОЛ1", quantity=4.0),
    ]

    links = link_by_code(positions)
    items = sum_within(positions, links)

    assert links == {1: 0}
    assert len(items) == 1
    assert len(items[0].members) == 2
    assert items[0].rows[0] == [positions[0]]
    assert items[0].rows[1] == [positions[1]]


def test_link_by_questionnaire_note() -> None:
    """Опросный лист связывается по коду из примечания, количество не проверяется."""
    positions = [
        vor(
            "Щебень",
            sheet_code="ЩПС-1",
            quantity=12.0,
            unit="т",
            note="согласно АБ-12-ОЛ1",
        ),
        questionnaire("Щебень", sheet_code="АБ-12-ОЛ1", quantity=1.0, unit="шт"),
    ]

    links = link_by_code(positions)

    assert links == {1: 0}


def test_link_requires_quantity_agreement() -> None:
    """Без совпадения количества чертёж к строке VOR не привязывается."""
    positions = [
        vor("Стеллаж СБ-50", sheet_code="АБ-12-ОЛ1", quantity=4.0, unit="шт"),
        drawing("Стеллаж СБ-50", sheet_code="АБ-12-ОЛ1", quantity=9.0),
    ]

    assert link_by_code(positions) == {}


def test_link_requires_common_prefix() -> None:
    """Разные имена без общего префикса не связываются, даже при том же шифре."""
    positions = [
        vor("Стеллаж СБ-50", sheet_code="АБ-12-ОЛ1", quantity=4.0),
        drawing("Лестница маршевая", sheet_code="АБ-12-ОЛ1", quantity=4.0),
    ]

    assert link_by_code(positions) == {}


def test_link_requires_digits_subset() -> None:
    """Цифры имени позиции должны входить в цифры имени строки VOR."""
    positions = [
        vor("Кабель 120", sheet_code="АБ-12-ОЛ1", quantity=2.0),
        drawing("Кабель 120-3", sheet_code="АБ-12-ОЛ1", quantity=2.0),
    ]

    assert link_by_code(positions) == {}


def test_one_vor_row_gets_one_link() -> None:
    """Одна строка VOR получает не более одной связи."""
    positions = [
        vor("Стеллаж СБ-50", sheet_code="АБ-12-ОЛ1", quantity=4.0),
        drawing("Стеллаж СБ-50", sheet_code="АБ-12-ОЛ1", quantity=4.0),
        drawing("Стеллаж СБ-50", sheet_code="АБ-12-ОЛ1", quantity=4.0),
    ]

    links = link_by_code(positions)

    assert links == {1: 0}


def test_link_same_sheet_two_codes() -> None:
    """«Б-16» и «Б-1,6» с одного листа связываются со своими строками."""
    positions = [
        vor("Балка Б-16", sheet_code="Б-16", quantity=2.0, unit="шт"),
        vor("Балка Б-1,6", sheet_code="Б-1,6", quantity=3.0, unit="шт"),
        drawing("Балка Б-16", sheet_code="Б-16", quantity=2.0),
        drawing("Балка Б-1,6", sheet_code="Б-1,6", quantity=3.0),
    ]

    links = link_by_code(positions)

    assert links == {2: 0, 3: 1}


def test_skip_positions_without_sheet_code() -> None:
    """Позиции без шифра пропускаются."""
    positions = [vor("Кабель", quantity=1.0), drawing("Кабель", quantity=1.0)]

    assert link_by_code(positions) == {}


def test_sheben_two_nodes_two_items() -> None:
    """«Щебень» двух узлов привязывается к двум строкам VOR — два предмета."""
    positions = [
        vor("Щебень", sheet_code="ЩПС-1", quantity=10.0, unit="т"),
        vor("Щебень", sheet_code="ЩПС-2", quantity=6.0, unit="т"),
        drawing("Щебень узел 1", sheet_code="ЩПС-1", quantity=10.0, unit="т"),
        drawing("Щебень узел 2", sheet_code="ЩПС-2", quantity=6.0, unit="т"),
    ]

    links = link_by_code(positions)
    items = sum_within(positions, links)

    assert links == {2: 0, 3: 1}
    assert len(items) == 2
    assert all(len(item.members) == 2 for item in items)
    assert [item.members[0].quantity for item in items] == [10.0, 6.0]


def test_linked_position_never_forms_own_item() -> None:
    """Связанная позиция не образует отдельный предмет."""
    positions = [
        vor("Стеллаж СБ-50", sheet_code="АБ-12-ОЛ1", quantity=4.0),
        drawing("Стеллаж СБ-50", sheet_code="АБ-12-ОЛ1", quantity=4.0),
    ]

    items = sum_within(positions, link_by_code(positions))

    assert len(items) == 1
    assert sum(len(rows) for rows in items[0].rows) == 2


def test_two_equal_rows_one_docx_table() -> None:
    """Две одинаковые строки одной таблицы DOCX — один предмет с обеими строками."""
    positions = [
        drawing("Кабель ВВГнг(А)-3х2,5", quantity=5.0, unit="м"),
        drawing("Кабель ВВГнг(А)-3х2,5", quantity=7.0, unit="м"),
    ]

    items = sum_within(positions, link_by_code(positions))

    assert len(items) == 1
    assert items[0].members[0].quantity == 12.0
    assert items[0].rows[0] == positions


def test_equal_rows_different_tables() -> None:
    """Одинаковые строки разных таблиц DOCX — два предмета."""
    positions = [
        drawing("Кабель ВВГнг(А)-3х2,5", table=1, quantity=5.0, unit="м"),
        drawing("Кабель ВВГнг(А)-3х2,5", table=2, quantity=5.0, unit="м"),
    ]

    items = sum_within(positions, link_by_code(positions))

    assert len(items) == 2
    assert all(not item.other_sheets for item in items)


def test_different_units_not_summed() -> None:
    """Разные единицы измерения не складываются."""
    positions = [
        drawing("Кабель ВВГнг(А)-3х2,5", quantity=5.0, unit="м"),
        drawing("Кабель ВВГнг(А)-3х2,5", quantity=5.0, unit="шт"),
    ]

    items = sum_within(positions, link_by_code(positions))

    assert len(items) == 2


def test_quantity_none_when_all_none() -> None:
    """Если количество не указано ни в одной строке, сумма остаётся ``None``."""
    positions = [
        drawing("Кабель ВВГнг(А)-3х2,5", quantity=None, unit="м"),
        drawing("Кабель ВВГнг(А)-3х2,5", quantity=None, unit="м"),
    ]

    items = sum_within(positions, link_by_code(positions))

    assert len(items) == 1
    assert items[0].members[0].quantity is None


def test_repeated_run_identical() -> None:
    """Повторный запуск даёт тот же результат."""
    positions = [
        vor("Кабель ВВГнг(А)-3х2,5", sheet="Лист 1", quantity=5.0, unit="м"),
        vor("Кабель ВВГнг(А)-3х2,5", sheet="Лист 2", quantity=5.0, unit="м"),
        vor("Стеллаж СБ-50", sheet="Лист 2", sheet_code="АБ-12-ОЛ1", quantity=4.0),
        drawing("Стеллаж СБ-50", sheet_code="АБ-12-ОЛ1", quantity=4.0),
    ]

    first = sum_within(positions, link_by_code(positions))
    second = sum_within(positions, link_by_code(positions))

    assert first == second
    assert [item.members[0].quantity for item in first] == [5.0, 5.0, 4.0]


def test_input_positions_unchanged() -> None:
    """Исходные позиции не изменяются."""
    positions = [
        vor("Кабель ВВГнг(А)-3х2,5", sheet="Лист 1", quantity=5.0, unit="м"),
        vor("Кабель ВВГнг(А)-3х2,5", sheet="Лист 2", quantity=5.0, unit="м"),
        vor("Стеллаж СБ-50", sheet="Лист 2", sheet_code="АБ-12-ОЛ1", quantity=4.0),
        drawing("Стеллаж СБ-50", sheet_code="АБ-12-ОЛ1", quantity=4.0),
    ]
    before = [position.model_dump() for position in positions]

    sum_within(positions, link_by_code(positions))

    assert [position.model_dump() for position in positions] == before


def test_item_is_dataclass_with_members_and_rows() -> None:
    """``Item`` хранит сводные позиции и исходные строки."""
    positions = [drawing("Кабель", quantity=2.0, unit="м")]

    items = sum_within(positions, {})

    assert isinstance(items[0], Item)
    assert items[0].members == [positions[0].model_copy(update={"quantity": 2.0})]
    assert items[0].rows == [[positions[0]]]
    assert items[0].other_sheets is False


def test_sum_key_used_for_grouping() -> None:
    """Группировка опирается на ``sum_key`` и единицу измерения."""
    positions = [
        drawing("Кабель ВВГнг(А)-3х2,5", quantity=1.0, unit="м"),
        drawing("Кабель ВВГнг(А)-3х2,5", quantity=2.0, unit="м"),
    ]
    assert sum_key(positions[0]) == sum_key(positions[1])
    assert compare_text(positions[0]) == compare_text(positions[1])


@pytest.mark.parametrize("quantity", [1.0, 2.5, 10.0])
def test_sum_precision(quantity: float) -> None:
    """Сумма округляется до шести знаков."""
    positions = [
        drawing("Кабель", quantity=quantity, unit="м"),
        drawing("Кабель", quantity=quantity, unit="м"),
    ]

    items = sum_within(positions, {})

    assert items[0].members[0].quantity == round(2 * quantity, 6)
