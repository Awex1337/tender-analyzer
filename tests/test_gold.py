"""Tests for the «Мат» reference estimate loader."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import openpyxl
import pytest

from tender.gold import load_gold
from tender.normalize import norm_unit
from tender.schema import Category, PositionList


def _row(
    number: int | None,
    name: object,
    unit: object = None,
    quantity: object = None,
    note: object = None,
) -> tuple[Any, ...]:
    """Build a ``B..I`` row of the «Мат» sheet."""
    return (number, name, unit, quantity, None, None, None, note)


def _write_sheet(
    path: Path, rows: list[tuple[Any, ...]], sheet_name: str = "Мат"
) -> Path:
    """Create a workbook whose ``sheet_name`` holds ``rows`` starting at column B."""
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = sheet_name
    for row in rows:
        # Column A stays empty, the loader reads columns B..I.
        sheet.append([None, *row])
    book.save(path)
    return path


# Header and note rows precede the first group; «ИТОГО» sits between a sub-header
# and its positions to prove that it is skipped instead of becoming a section.
GOLD_ROWS: list[tuple[Any, ...]] = [
    _row(1, "Лист «Мат» — эталонный сметный лист"),
    _row(2, "Примечание: цены указаны с НДС"),
    _row(None, "ОБОРУДОВАНИЕ 1"),
    _row(3, "Насос центробежный", "шт", 3),
    _row(4, "Кабель\tКВВГЭнг 4х1,5", "м", 120, "Оборудование предоставляет Заказчик"),
    _row(5, "Шкаф управления ЩУ-1", "шт", 1, 25000),
    _row(None, "ЗУ"),
    _row(None, "МАТЕРИАЛ"),
    _row(None, "Материалы АОПО"),
    _row(None, "ИТОГО по материалам"),
    _row(6, "Краска эмаль", "кг", 10),
    _row(7, "Краска эмаль", "кг", 25),
]

TENDER = "Тендер № 42"


@pytest.fixture()
def gold(tmp_path: Path) -> PositionList:
    """Load the reference estimate from a workbook built on the fly."""
    return load_gold(_write_sheet(tmp_path / "Мат эталон.xlsx", GOLD_ROWS), TENDER)


def test_metadata(gold: PositionList) -> None:
    assert gold.tender == TENDER
    assert gold.origin == "gold"


def test_only_positions_are_collected(gold: PositionList) -> None:
    # Headers, notes, sub-headers and totals never become positions.
    assert [position.name for position in gold.positions] == [
        "Насос центробежный",
        "Кабель",
        "Шкаф управления ЩУ-1",
        "Краска эмаль",
        "Краска эмаль",
    ]


def test_equipment_group_and_position(gold: PositionList) -> None:
    pump = gold.positions[0]

    assert pump.group == "ОБОРУДОВАНИЕ 1"
    # The group header resets the sections collected before it.
    assert pump.section is None
    assert pump.category is Category.EQUIPMENT
    assert pump.mark is None
    assert pump.quantity == 3.0
    assert pump.unit_raw == "шт"
    assert pump.unit == norm_unit("шт")


def test_name_and_mark_are_split_on_tab(gold: PositionList) -> None:
    cable = gold.positions[1]

    assert cable.name == "Кабель"
    assert cable.mark == "КВВГЭнг 4х1,5"
    assert cable.group == "ОБОРУДОВАНИЕ 1"
    assert cable.category is Category.EQUIPMENT
    assert cable.quantity == 120.0
    assert cable.unit_raw == "м"


def test_customer_supplied_flag_comes_from_note(gold: PositionList) -> None:
    cable = gold.positions[1]

    assert cable.note == "Оборудование предоставляет Заказчик"
    assert cable.customer_supplied is True


def test_numeric_note_is_ignored(gold: PositionList) -> None:
    cabinet = gold.positions[2]

    # A price in column I is not a note.
    assert cabinet.note is None
    assert cabinet.customer_supplied is False
    assert cabinet.quantity == 1.0
    assert cabinet.unit_raw == "шт"


def test_subheader_becomes_section_and_total_is_skipped(gold: PositionList) -> None:
    paint = gold.positions[3]

    assert paint.group == "МАТЕРИАЛ"
    # «Материалы АОПО» is a sub-header, not a group; «ИТОГО» did not overwrite it.
    assert paint.section == "Материалы АОПО"
    assert paint.category is Category.MATERIAL


def test_duplicates_are_kept(gold: PositionList) -> None:
    first, second = gold.positions[3], gold.positions[4]

    assert (first.name, first.quantity) == ("Краска эмаль", 10.0)
    assert (second.name, second.quantity) == ("Краска эмаль", 25.0)


def test_sources_point_to_the_workbook(gold: PositionList) -> None:
    expected_rows = [4, 5, 6, 11, 12]

    for position, row in zip(gold.positions, expected_rows):
        assert len(position.sources) == 1
        source = position.sources[0]
        assert source.file == "Мат эталон.xlsx"
        assert source.sheet == "Мат"
        assert source.row == row
        assert source.snippet is not None
        assert 0 < len(source.snippet) <= 300


def test_snippet_is_truncated(tmp_path: Path) -> None:
    path = _write_sheet(
        tmp_path / "long.xlsx",
        [_row(None, "МАТЕРИАЛ"), _row(1, "Краска эмаль " + "Х" * 400, "кг", 5)],
    )

    result = load_gold(path, TENDER)

    assert len(result.positions) == 1
    snippet = result.positions[0].sources[0].snippet
    assert snippet is not None
    assert len(snippet) == 300


def test_non_numeric_quantity_is_dropped(tmp_path: Path) -> None:
    path = _write_sheet(
        tmp_path / "text_qty.xlsx",
        [_row(None, "МАТЕРИАЛ"), _row(1, "Краска эмаль", "кг", "десять")],
    )

    result = load_gold(path, TENDER)

    assert len(result.positions) == 1
    assert result.positions[0].quantity is None


def test_missing_sheet_raises_value_error(tmp_path: Path) -> None:
    path = _write_sheet(
        tmp_path / "no_mat.xlsx",
        [_row(1, "Насос центробежный", "шт", 1)],
        sheet_name="Лист1",
    )

    with pytest.raises(ValueError) as excinfo:
        load_gold(path, TENDER)

    message = str(excinfo.value)
    assert "Мат" in message
    assert path.name in message
