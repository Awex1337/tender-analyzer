"""Tests for tender position schemas and JSON persistence helpers."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from tender.schema import (
    Category,
    Position,
    PositionList,
    SourceRef,
    load_positions,
    save_positions,
)


def make_position_list() -> PositionList:
    """Build a small position list with Cyrillic text and nested sources."""
    return PositionList(
        tender="Тендер № 42 — поставка оборудования",
        origin="gold",
        positions=[
            Position(
                name="Насос центробежный",
                mark="К-100",
                gost="ГОСТ 12345-2020",
                characteristics="Расход 100 м³/ч, напор 32 м",
                quantity=2.5,
                unit="шт.",
                unit_raw="штука",
                category=Category.EQUIPMENT,
                group="Насосное оборудование",
                section="Раздел 1",
                customer_supplied=True,
                note="Поставка в комплекте с электродвигателем",
                sources=[
                    SourceRef(
                        file="смета.xlsx",
                        sheet="Лист1",
                        row=7,
                        snippet="Насос центробежный К-100 — 2.5 шт.",
                    ),
                    SourceRef(file="ведомость.pdf", page=3),
                ],
                confidence=0.87,
            ),
            Position(
                name="Кабель МГШв 4х16",
                category=Category.MATERIAL,
                quantity=120.0,
                unit="м",
            ),
        ],
    )


def test_position_defaults() -> None:
    """A position with only a name gets empty sources and False flag."""
    first = Position(name="Болт М8")
    second = Position(name="Гайка М8")

    assert first.sources == []
    assert first.customer_supplied is False
    assert first.category is None
    assert first.quantity is None
    # Default lists must not be shared between instances.
    assert first.sources is not second.sources


def test_save_positions_writes_readable_cyrillic(tmp_path: Path) -> None:
    """Saved JSON keeps Cyrillic literals and string enum values."""
    target = tmp_path / "nested" / "dir" / "positions.json"

    save_positions(target, make_position_list())

    raw = target.read_text(encoding="utf-8")
    assert "Насос центробежный" in raw
    assert "\\u04" not in raw

    data = json.loads(raw)
    assert data["tender"].startswith("Тендер № 42")
    assert data["origin"] == "gold"
    assert data["positions"][0]["category"] == "equipment"
    assert data["positions"][1]["category"] == "material"


def test_round_trip_preserves_data(tmp_path: Path) -> None:
    """load_positions(save_positions(x)) returns an equal object."""
    original = make_position_list()
    target = tmp_path / "positions.json"

    save_positions(target, original)
    loaded = load_positions(target)

    assert loaded == original

    position = loaded.positions[0]
    assert position.category is Category.EQUIPMENT
    assert position.quantity == 2.5
    assert [source.file for source in position.sources] == [
        "смета.xlsx",
        "ведомость.pdf",
    ]
    assert position.sources[1].page == 3


def test_invalid_field_types_are_rejected() -> None:
    """Wrong types raise ValidationError instead of being silently accepted."""
    with pytest.raises(ValidationError):
        Position(name=42)

    with pytest.raises(ValidationError):
        Position(name="Насос", quantity="много")

    with pytest.raises(ValidationError):
        PositionList(tender="Тендер", origin="unknown", positions=[])


def test_invalid_category_is_rejected() -> None:
    """An unknown category value raises ValidationError."""
    with pytest.raises(ValidationError):
        Position(name="Насос", category="оборудование")
