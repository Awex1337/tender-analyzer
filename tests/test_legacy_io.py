"""Tests for :func:`tender.legacy_io.load_legacy_xlsx`."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import openpyxl
import pytest

from tender.legacy_io import load_legacy_xlsx
from tender.schema import Category, PositionList

# Russian header keys of the legacy format (case and padding vary on purpose).
HEADERS: list[str] = [
    "Наименование",
    "Марка",
    "ГОСТ",
    "Характеристики",
    "Количество",
    "Ед_изм",
    "Тип",
    "Примечание",
]

TENDER = "Тендер-1"


def _write_workbook(
    path: Path, rows: Sequence[Sequence[Any]], headers: Sequence[str] = HEADERS
) -> Path:
    """Create a legacy-format workbook with ``headers`` followed by ``rows``."""
    workbook = openpyxl.Workbook()
    sheet = workbook.worksheets[0]
    sheet.append(list(headers))
    for row in rows:
        sheet.append(list(row))
    workbook.save(path)
    return path


def _load(tmp_path: Path, rows: Sequence[Sequence[Any]]) -> PositionList:
    """Write a legacy workbook into ``tmp_path`` and read it back."""
    path = _write_workbook(tmp_path / "legacy.xlsx", rows)
    return load_legacy_xlsx(path, tender=TENDER)


@pytest.mark.parametrize(
    ("raw_quantity", "raw_unit", "expected_quantity", "expected_unit"),
    [
        ("118 шт.", "шт.", 118.0, "шт"),
        ("15м", "п.м.", 15.0, "м"),
        ("1,5", "м", 1.5, "м"),
        (42, "шт.", 42.0, "шт"),
    ],
)
def test_quantity_and_unit(
    tmp_path: Path,
    raw_quantity: Any,
    raw_unit: str,
    expected_quantity: float,
    expected_unit: str | None,
) -> None:
    result = _load(tmp_path, [["Стеллаж", "СТ-250", None, None, raw_quantity, raw_unit, None, None]])

    assert len(result.positions) == 1
    position = result.positions[0]
    assert position.quantity == expected_quantity
    assert position.unit_raw == raw_unit
    assert position.unit == expected_unit


def test_quantity_without_number_is_none(tmp_path: Path) -> None:
    result = _load(
        tmp_path,
        [
            ["Болт", None, None, None, "по проекту", "шт.", None, None],
            ["Гайка", None, None, None, None, None, None, None],
        ],
    )

    assert [position.quantity for position in result.positions] == [None, None]


def test_rows_without_name_are_skipped(tmp_path: Path) -> None:
    result = _load(
        tmp_path,
        [
            ["Стеллаж", None, None, None, "1 шт.", "шт.", None, None],  # row 2
            ["   ", None, None, None, "5 шт.", "шт.", None, None],  # row 3: skipped
            [None, None, None, None, "7 м", "м", None, None],  # row 4: skipped
            ["Профиль", None, None, None, "2 м", "м", None, None],  # row 5
            [None, None, None, None, None, None, None, None],  # trailing blank row
        ],
    )

    assert [position.name for position in result.positions] == ["Стеллаж", "Профиль"]
    # Row numbers are the real ones: the header is row 1.
    assert [position.sources[0].row for position in result.positions] == [2, 5]


@pytest.mark.parametrize(
    ("raw_type", "expected"),
    [
        ("основное_оборудование", Category.EQUIPMENT),
        ("основное оборудование", Category.EQUIPMENT),
        ("расходный_материал", Category.MATERIAL),
        ("расходный материал", Category.MATERIAL),
        ("", None),
        (None, None),
        ("прочее", None),
    ],
)
def test_category_variants(tmp_path: Path, raw_type: Any, expected: Category | None) -> None:
    result = _load(
        tmp_path, [["Позиция", None, None, None, "1 шт.", "шт.", raw_type, None]]
    )

    assert len(result.positions) == 1
    assert result.positions[0].category is expected


def test_metadata_and_sources(tmp_path: Path) -> None:
    rows = [
        [
            "Стеллаж металлический",
            "СТ-250",
            "ГОСТ 12345-99",
            "H=2000 мм, W=1000 мм",
            "118 шт.",
            "шт.",
            "основное_оборудование",
            "Поставка со склада",
        ],
        ["Профиль труба", "30x20", None, None, "15м", "п.м.", "расходный_материал", None],
    ]

    result = _load(tmp_path, rows)

    assert isinstance(result, PositionList)
    assert result.tender == TENDER
    assert result.origin == "legacy"
    assert len(result.positions) == 2

    first = result.positions[0]
    assert first.name == "Стеллаж металлический"
    assert first.mark == "СТ-250"
    assert first.gost == "ГОСТ 12345-99"
    assert first.characteristics == "H=2000 мм, W=1000 мм"
    assert first.note == "Поставка со склада"
    assert first.category is Category.EQUIPMENT
    assert first.sources[0].file == "legacy.xlsx"
    assert first.sources[0].row == 2
    assert first.sources[0].sheet is None

    second = result.positions[1]
    assert second.mark == "30x20"
    assert second.gost is None
    assert second.characteristics is None
    assert second.note is None
    assert second.category is Category.MATERIAL
    assert second.sources[0].file == "legacy.xlsx"
    assert second.sources[0].row == 3


def test_unknown_columns_are_ignored(tmp_path: Path) -> None:
    path = _write_workbook(
        tmp_path / "legacy.xlsx",
        [["A-1", "Стеллаж", "СТ-250"], ["A-2", "Профиль", None]],
        headers=["Код", "Наименование", "Марка"],
    )

    result = load_legacy_xlsx(path, tender=TENDER)

    assert [position.name for position in result.positions] == ["Стеллаж", "Профиль"]


def test_missing_name_column_raises(tmp_path: Path) -> None:
    path = _write_workbook(
        tmp_path / "legacy.xlsx", [["СТ-250", "1 шт."]], headers=["Марка", "Количество"]
    )

    with pytest.raises(ValueError, match="наименование"):
        load_legacy_xlsx(path, tender=TENDER)
