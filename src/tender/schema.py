"""Pydantic schemas for tender positions and their JSON persistence."""

from __future__ import annotations

import json
from enum import Enum
from pathlib import Path
from typing import Literal, TypeAlias

from pydantic import BaseModel, Field, field_validator

# Allowed values for ``PositionList.origin``.
Origin: TypeAlias = Literal["gold", "legacy", "pipeline"]

# Allowed values for entries of ``Position.flags``.
Flag: TypeAlias = Literal[
    "summed",
    "node_multiplied",
    "node_metal",
    "unit_default",
    "category_llm",
    "units_differ",
    "pdf_unit_conflict",
    "ocr",
    "not_in_supply",
    "other_sheets",
    "qty_mixed",
    "qty_unverified",
    "qty_unallocated",
    "drawing_hold",
    "work_volume",
    "load_table",
    "existing_scheme",
    "product_parts",
    "requirements_only",
    "maybe_repeat",
    "estimate_supply",
    "kind_llm",
]

#: Пометка позиции, в ячейке количества которой стояло несколько чисел: её количество неизвестно.
QTY_MIXED: Flag = "qty_mixed"
#: Количество модели не удалось подтвердить в исходной ячейке.
QTY_UNVERIFIED: Flag = "qty_unverified"
#: Общий итог другого документа нельзя отнести к конкретной строке.
QTY_UNALLOCATED: Flag = "qty_unallocated"
#: Table rows that are not supply: work volumes, electrical loads, an operating scheme.
WORK_VOLUME: Flag = "work_volume"
LOAD_TABLE: Flag = "load_table"
EXISTING_SCHEME: Flag = "existing_scheme"
#: Contents of one product (a cabinet, a terminal) that is supplied assembled.
PRODUCT_PARTS: Flag = "product_parts"
#: A product from a requirements table that has no quantity column.
REQUIREMENTS_ONLY: Flag = "requirements_only"
#: Оборудование или материал из сметы: в перечень берётся из спецификаций, а не отсюда.
ESTIMATE_SUPPLY: Flag = "estimate_supply"
#: Работа, похожая на работу из другого документа: цену нельзя посчитать дважды.
MAYBE_REPEAT: Flag = "maybe_repeat"
#: Вид строки (работа, машина или поставка) определила модель.
KIND_LLM: Flag = "kind_llm"


class Category(str, Enum):
    """Category of a tender position."""

    EQUIPMENT = "equipment"
    MATERIAL = "material"
    # Не поставка: отдельные части того же перечня.
    WORK = "work"
    MACHINE = "machine"


#: Категории, которые оборудованием и материалами не являются.
JOB_CATEGORIES = frozenset({Category.WORK, Category.MACHINE})

#: Категории поставки в порядке показа.
SUPPLY_CATEGORIES = (Category.EQUIPMENT, Category.MATERIAL)


class GoldQuantity(BaseModel):
    """Значение ячейки эталона до разбора. Итог хранится в Position.quantity."""

    cell: str = ""
    raw: str | None = None
    data_type: str | None = None
    cached: str | None = None
    cached_type: str | None = None
    method: str | None = None
    warning: str | None = None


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
    #: Лист чертежа, а не текстовой части или спецификации.
    drawing: bool = False
    gold_quantity: GoldQuantity | None = Field(default=None, exclude_if=lambda v: v is None)


class Branch(BaseModel):
    """Во что входит строка: изделие с составом или общее название с размерами под ним.

    Место главной строки — таблица и строка того же файла, что у самой позиции; ``row`` равен 0,
    когда изделие названо в подписи таблицы.
    """

    kind: Literal["kit", "sizes"] = "kit"
    title: str
    table: int | None = None
    row: int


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
    #: Объект (подстанция, здание), если их в тендере несколько и он ясен: см. :mod:`tender.sites`.
    site: str | None = None
    #: Как объект записан у строки, если похожие записи сочтены одним объектом, но это не точно.
    site_written: str | None = None
    customer_supplied: bool = False
    note: str | None = None
    sources: list[SourceRef] = Field(default_factory=list)
    confidence: float | None = Field(default=None, ge=0, le=1)
    qty_conflict: bool = False
    quantity_by_source: dict[str, str] = Field(default_factory=dict)
    flags: list[Flag] = Field(default_factory=list)
    #: Во что строка входит по документу: см. :mod:`tender.extract.branches`.
    branch: Branch | None = None

    @field_validator("flags")
    @classmethod
    def _known_flags(cls, value: list[str]) -> list[str]:
        """Отклонить флаги, отсутствующие в списке разрешённых."""
        allowed = set(getattr(Flag, "__args__", ()))
        unknown = [item for item in value if item not in allowed]
        if unknown:
            raise ValueError(f"unknown flags: {', '.join(unknown)}")
        return value


def is_supply(position: Position) -> bool:
    """True для оборудования и материалов, False для работ и машин."""
    return position.category not in JOB_CATEGORIES


class PositionList(BaseModel):
    """A named collection of positions together with its origin."""

    tender: str
    origin: Origin
    positions: list[Position] = Field(default_factory=list)


class RejectedPosition(BaseModel):
    """A position dropped during matching, with the reason for rejection."""

    position: Position
    reason: str


class NodeDetail(BaseModel):
    """A node of a metal structure and the position it produced."""

    node: str
    count: float
    position: Position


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
