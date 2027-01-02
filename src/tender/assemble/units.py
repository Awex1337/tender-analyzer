"""Доводка единиц измерения позиций после сборки перечня."""

from __future__ import annotations

import re

from tender.schema import Position

__all__ = ["finish_units"]

# Хвост вида ", шт" / ", м." в конце наименования.
_UNIT_TAIL_RE = re.compile(
    r"(?i)\s*,\s*(шт|компл|к-т|м|м2|м3|кг|т|л)\.?\s*$"
)

# Наименования, для которых единицей по умолчанию является метр.
_METER_KEYWORDS: tuple[str, ...] = ("кабел", "провод", "металлорукав")


#: Чем изделие снабжено: «ящик с кабельным зажимом» — ящик, а не кабель.
_EQUIPPED_RE = re.compile(r"\sсо?\s")


def _is_pdf_table(position: Position) -> bool:
    """True, если позиция пришла из таблицы PDF-документа."""
    return any(
        source.file.lower().endswith(".pdf") and source.table is not None
        for source in position.sources
    )


def _strip_unit_tail(position: Position) -> None:
    """Отрезать хвост с единицей от наименования и подставить её в ``unit``."""
    match = _UNIT_TAIL_RE.search(position.name)
    if match is None:
        return

    position.name = position.name[: match.start()].rstrip()
    if not position.unit:
        position.unit = match.group(1).lower()


def _apply_pdf_default(position: Position) -> None:
    """Подставить единицу по умолчанию для позиций из таблиц PDF."""
    if position.unit or position.quantity is None or not _is_pdf_table(position):
        return

    name = _EQUIPPED_RE.split(position.name.lower(), maxsplit=1)[0]
    if any(keyword in name for keyword in _METER_KEYWORDS):
        position.unit = "м"
    elif float(position.quantity).is_integer():
        position.unit = "шт"
    else:
        return

    if "unit_default" not in position.flags:
        position.flags.append("unit_default")


def finish_units(positions: list[Position]) -> list[Position]:
    """Отделить хвосты единиц в ``unit`` и проставить значения по умолчанию."""
    for position in positions:
        if "pdf_unit_conflict" in position.flags:
            continue
        _strip_unit_tail(position)
        _apply_pdf_default(position)
    return positions
