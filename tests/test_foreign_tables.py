"""Таблицы, похожие на спецификацию, но не о поставке (придуманные листы)."""

from __future__ import annotations

import pytest

from tender.assemble.cleanup import clean_positions
from tender.assemble.merge import Item, build_positions
from tender.pdf.layout import PageLayout, Word
from tender.pdf.spec_pages import ForeignTables
from tender.pdf.table import RawTable
from tender.schema import (
    EXISTING_SCHEME,
    LOAD_TABLE,
    PRODUCT_PARTS,
    WORK_VOLUME,
    Position,
    SourceRef,
)

_HEADER = ["№ п/п", "Наименование", "Ед. изм.", "Кол-во"]
_ROLES = {"name": 1, "unit": 2, "qty": 3}


def _table(page: int, caption: str = "", header: list[str] | None = None) -> RawTable:
    return RawTable(
        page=page, header=header or _HEADER, roles=_ROLES, caption=caption, rows=[["1", "Рейка", "шт", "2"]]
    )


def test_work_volume_continues_on_next_page() -> None:
    """Ведомость работ подписана на первой странице, а продолжается на следующих."""
    foreign = ForeignTables()
    assert foreign.flag(_table(3, "Ведомость объёмов работ"), None) == WORK_VOLUME
    assert foreign.flag(_table(4, "2 17"), None) == WORK_VOLUME
    assert foreign.flag(_table(5, "Ведомость материалов"), None) is None
    assert foreign.flag(_table(6), None) is None


@pytest.mark.parametrize(
    ("page", "header"), [(9, _HEADER), (4, ["Поз.", "Наименование", "Ед.", "Кол."])]
)
def test_other_table_is_not_a_continuation(page: int, header: list[str]) -> None:
    """Через страницу или с другой шапкой — уже другая таблица."""
    foreign = ForeignTables()
    foreign.flag(_table(3, "Ведомость объемов работ"), None)
    assert foreign.flag(_table(page, "", header), None) is None


def test_volume_with_materials_is_kept() -> None:
    """Ведомость работ и материалов содержит поставку."""
    assert ForeignTables().flag(_table(1, "Ведомость объемов работ и материалов"), None) is None


def test_load_table() -> None:
    """В таблице нагрузок перечислены потребители."""
    header = ["№", "Наименование потребителя", "Мощность", "Количество"]
    assert ForeignTables().flag(_table(1, "", header), None) == LOAD_TABLE


@pytest.mark.parametrize(("top", "expected"), [(750.0, EXISTING_SCHEME), (100.0, None)])
def test_operating_scheme_by_title_in_stamp(top: float, expected: str | None) -> None:
    """«Нормальная схема» — название листа, только если стоит в углу со штампом."""
    words = [
        Word(text="Нормальная", x0=700, x1=760, top=top, bottom=top + 10),
        Word(text="схема", x0=765, x1=800, top=top, bottom=top + 10),
    ]
    layout = PageLayout(number=1, width=1000.0, height=1000.0, words=words)
    assert ForeignTables().flag(_table(1), layout) == expected


@pytest.mark.parametrize(
    ("flag", "reason"),
    [
        (WORK_VOLUME, "ведомость объёмов работ"),
        (LOAD_TABLE, "таблица нагрузок"),
        (EXISTING_SCHEME, "существующее оборудование"),
    ],
)
def test_foreign_rows_are_rejected_with_reason(flag: str, reason: str) -> None:
    """Строка не исчезает молча: у отброшенной есть причина."""
    kept, rejected = clean_positions([Position(name="Рейка", quantity=2, unit="шт", flags=[flag])])
    assert kept == []
    assert [item.reason for item in rejected] == [reason]


def test_heading_cut_by_column_border() -> None:
    """Заголовок, разрезанный границей графы, — не позиция; позиция с маркой остаётся."""
    kept, rejected = clean_positions(
        [
            Position(name="Учебное", mark="оборудование"),
            Position(name="Учебное", mark="оборудование", quantity=1, unit="шт"),
        ]
    )
    assert [item.quantity for item in kept] == [1]
    assert [item.reason for item in rejected] == ["заголовок раздела"]


def _row(file: str, row: int, quantity: float | None) -> Position:
    source = SourceRef(file=file, page=1, table=1, row=row)
    return Position(name="Модуль учебный", quantity=quantity, unit="шт", sources=[source])


def _build(*documents: list[Position]) -> list[float | None]:
    item = Item(members=[rows[0] for rows in documents], rows=[list(rows) for rows in documents])
    return [position.quantity for position in build_positions(item)]


def test_summary_document_with_more_rows_is_main() -> None:
    """Вещь нужна в двух системах: в сводной ведомости две строки, обе остаются, не складываясь."""
    assert _build([_row("a.pdf", 1, 1)], [_row("b.pdf", 1, 1), _row("b.pdf", 2, 3)]) == [1, 3]


def test_document_without_same_quantity_is_not_main() -> None:
    """Сводная ведомость не подтверждает количество: остаётся строка раздела."""
    assert _build([_row("a.pdf", 1, 5)], [_row("b.pdf", 1, 1), _row("b.pdf", 2, 3)]) == [5]
    assert _build([_row("a.pdf", 1, 1)], [_row("b.pdf", 1, 1), _row("b.pdf", 2, None)]) == [1]


def test_product_parts_and_continuation() -> None:
    """Начинка шкафа — не отдельная закупка, продолжение таблицы узнаётся по подписи."""
    foreign = ForeignTables()
    assert foreign.flag(_table(3, "Таблица 2 – Комплектация УЧ 07.01"), None) == PRODUCT_PARTS
    assert foreign.flag(_table(4, "41 Окончание таблицы 2"), None) == PRODUCT_PARTS
    assert foreign.flag(_table(5, "Таблица 3 – Комплектация поставки"), None) is None


@pytest.mark.parametrize(
    ("note", "reason"),
    [("Существующий", "существующее оборудование"), ("Зарезервировано", "место под оборудование"),
     ("Установка в существующий шкаф", None), ("Проектируемый", None)],
)
def test_note_about_installed_equipment(note: str, reason: str | None) -> None:
    """Уже установленное не закупают, а установка в существующий шкаф — закупка."""
    _, rejected = clean_positions([Position(name="Панель", quantity=1, unit="шт", note=note)])
    assert [item.reason for item in rejected] == ([reason] if reason else [])
