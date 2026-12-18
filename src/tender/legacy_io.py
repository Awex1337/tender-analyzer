"""Reader for tender workbooks produced by the legacy tooling."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import openpyxl

from tender.normalize import norm_unit
from tender.schema import Category, Position, PositionList, SourceRef

__all__ = ["load_legacy_xlsx"]

# Legacy header keys (already stripped and lower-cased) mapped onto field names.
_HEADER_TO_FIELD: dict[str, str] = {
    "наименование": "name",
    "марка": "mark",
    "гост": "gost",
    "характеристики": "characteristics",
    "количество": "quantity",
    "ед_изм": "unit_raw",
    "тип": "category",
    "примечание": "note",
}

# Header key that must be present for a workbook to be readable.
_NAME_HEADER = "наименование"
_NAME_FIELD = "name"

# First number inside a free-form quantity cell: "118 шт.", "15м", "1,5".
_NUMBER_RE = re.compile(r"-?\d+(?:[.,]\d+)?")

# Raw ``тип`` values (normalized) mapped onto tender categories.
_CATEGORY_LOOKUP: dict[str, Category] = {
    "основное оборудование": Category.EQUIPMENT,
    "расходный материал": Category.MATERIAL,
}


def _cell(row: tuple[Any, ...], index: int | None) -> Any:
    """Return the value of a column, or ``None`` when the row is shorter."""
    if index is None or index >= len(row):
        return None
    return row[index]


def _text(value: Any) -> str | None:
    """Convert a cell into a stripped string; empty cells become ``None``."""
    if value is None:
        return None
    text = value if isinstance(value, str) else str(value)
    stripped = text.strip()
    return stripped or None


def _quantity(value: Any) -> float | None:
    """Take the first number of a cell and cast it to ``float``."""
    text = _text(value)
    if text is None:
        return None
    match = _NUMBER_RE.search(text)
    if match is None:
        return None
    return float(match.group().replace(",", "."))


def _category(value: Any) -> Category | None:
    """Map a raw ``тип`` cell onto a :class:`Category` (``None`` when unknown)."""
    text = _text(value)
    if text is None:
        return None
    normalized = " ".join(text.lower().replace("_", " ").split())
    return _CATEGORY_LOOKUP.get(normalized)


def _header_columns(header_row: tuple[Any, ...]) -> dict[str, int]:
    """Map known header keys onto 0-based column indexes; unknown ones are ignored."""
    columns: dict[str, int] = {}
    for index, value in enumerate(header_row):
        key = _text(value)
        if key is None:
            continue
        field = _HEADER_TO_FIELD.get(key.lower())
        # The first column wins when a header repeats.
        if field is not None and field not in columns:
            columns[field] = index
    return columns


def load_legacy_xlsx(path: str | Path, tender: str) -> PositionList:
    """Read the legacy workbook at ``path`` into a :class:`PositionList`.

    The first worksheet is used and its first row holds the header. Rows without a
    name are skipped and unknown columns are ignored. Row numbers stored in
    :class:`~tender.schema.SourceRef` are the real ones (the header is row 1).
    """
    source = Path(path)
    file_name = source.name

    workbook = openpyxl.load_workbook(source, data_only=True, read_only=True)
    try:
        sheet = workbook.worksheets[0]
        iterator = sheet.iter_rows(values_only=True)

        # The first row is the header; data rows keep their real numbers (from 2).
        header_row = next(iterator, ())
        rows = enumerate(iterator, start=2)
        columns = _header_columns(header_row)
        if _NAME_FIELD not in columns:
            raise ValueError(
                f"В файле «{file_name}» нет обязательной колонки «{_NAME_HEADER}»."
            )

        positions: list[Position] = []
        for row_number, row in rows:
            name = _text(_cell(row, columns[_NAME_FIELD]))
            if name is None:
                continue

            unit_raw = _text(_cell(row, columns.get("unit_raw")))
            positions.append(
                Position(
                    name=name,
                    mark=_text(_cell(row, columns.get("mark"))),
                    gost=_text(_cell(row, columns.get("gost"))),
                    characteristics=_text(_cell(row, columns.get("characteristics"))),
                    quantity=_quantity(_cell(row, columns.get("quantity"))),
                    unit=norm_unit(unit_raw),
                    unit_raw=unit_raw,
                    category=_category(_cell(row, columns.get("category"))),
                    note=_text(_cell(row, columns.get("note"))),
                    sources=[SourceRef(file=file_name, row=row_number)],
                )
            )

        return PositionList(tender=tender, origin="legacy", positions=positions)
    finally:
        workbook.close()
