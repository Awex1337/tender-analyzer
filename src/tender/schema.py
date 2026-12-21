"""Pydantic schemas for tender positions and their JSON persistence."""

from __future__ import annotations

import json
from enum import Enum
from pathlib import Path
from typing import Literal, TypeAlias

from pydantic import BaseModel, Field

# Allowed values for ``PositionList.origin``.
Origin: TypeAlias = Literal["gold", "legacy", "pipeline"]


class Category(str, Enum):
    """Category of a tender position."""

    EQUIPMENT = "equipment"
    MATERIAL = "material"


class SourceRef(BaseModel):
    """Reference to the document fragment a position was extracted from."""

    file: str
    sheet: str | None = None
    page: int | None = None
    row: int | None = None
    table: int | None = None
    snippet: str | None = None
    sheet_code: str | None = None
    sheet_title: str | None = None
    ocr: bool = False


class Position(BaseModel):
    """A single tender position (equipment or material)."""

    name: str
    mark: str | None = None
    gost: str | None = None
    characteristics: str | None = None
    quantity: float | None = None
    unit: str | None = None
    unit_raw: str | None = None
    category: Category | None = None
    group: str | None = None
    section: str | None = None
    customer_supplied: bool = False
    note: str | None = None
    sources: list[SourceRef] = Field(default_factory=list)
    confidence: float | None = Field(default=None, ge=0, le=1)


class PositionList(BaseModel):
    """A named collection of positions together with its origin."""

    tender: str
    origin: Origin
    positions: list[Position] = Field(default_factory=list)


def save_positions(path: str | Path, positions: PositionList) -> None:
    """Write ``positions`` to ``path`` as UTF-8 JSON.

    Parent directories are created on demand. Non-ASCII characters (e.g. Cyrillic)
    are stored literally instead of ``\\uXXXX`` escapes, and enum fields are
    serialized as their string values.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)

    payload = json.dumps(
        positions.model_dump(mode="json"), ensure_ascii=False, indent=2
    )
    target.write_text(payload + "\n", encoding="utf-8")


def load_positions(path: str | Path) -> PositionList:
    """Read a JSON file from ``path`` and validate it as a :class:`PositionList`."""
    text = Path(path).read_text(encoding="utf-8")
    return PositionList.model_validate_json(text)
