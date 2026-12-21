"""Тесты фазы 5: новые поля ``Position`` и модели отклонений/узлов."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from tender.schema import (
    Category,
    NodeDetail,
    Position,
    PositionList,
    RejectedPosition,
    SourceRef,
    load_positions,
    save_positions,
)

OLD_POSITION_JSON = {
    "name": "Балка двутавровая",
    "mark": "Б1",
    "quantity": 12.5,
    "unit": "т",
    "category": "equipment",
    "sources": [{"file": "TECH/1.docx", "page": 3}],
}


def make_position(**kwargs: object) -> Position:
    return Position(name="Кабель ВВГнг(А)-3х2.5", **kwargs)  # type: ignore[arg-type]


def test_new_fields_have_defaults() -> None:
    position = make_position()

    assert position.qty_conflict is False
    assert position.quantity_by_source == {}
    assert position.flags == []


def test_new_fields_are_not_shared_between_instances() -> None:
    first = make_position()
    second = make_position()

    first.flags.append("ocr")
    first.quantity_by_source["TECH/1.docx"] = "10 м"

    assert second.flags == []
    assert second.quantity_by_source == {}


def test_new_fields_round_trip(tmp_path: Path) -> None:
    position = make_position(
        qty_conflict=True,
        quantity_by_source={
            "TECH/1.docx": "100 м",
            "VOR/2.xlsx": "120 м",
        },
        flags=["units_differ", "ocr", "other_sheets"],
    )
    payload = PositionList(tender="Т-1", origin="pipeline", positions=[position])
    path = tmp_path / "positions.json"

    save_positions(path, payload)
    loaded = load_positions(path)

    assert loaded.positions[0].qty_conflict is True
    assert loaded.positions[0].quantity_by_source == {
        "TECH/1.docx": "100 м",
        "VOR/2.xlsx": "120 м",
    }
    assert loaded.positions[0].flags == ["units_differ", "ocr", "other_sheets"]


def test_new_fields_serialized_as_plain_json(tmp_path: Path) -> None:
    position = make_position(
        qty_conflict=True,
        quantity_by_source={"TECH/1.docx": "100 м"},
        flags=["summed"],
    )
    path = tmp_path / "positions.json"

    save_positions(path, PositionList(tender="Т-1", origin="pipeline", positions=[position]))

    raw = json.loads(path.read_text(encoding="utf-8"))
    item = raw["positions"][0]

    assert item["qty_conflict"] is True
    assert item["quantity_by_source"] == {"TECH/1.docx": "100 м"}
    assert item["flags"] == ["summed"]


def test_old_json_loads_with_defaults(tmp_path: Path) -> None:
    path = tmp_path / "old.json"
    path.write_text(
        json.dumps(
            {"tender": "Т-1", "origin": "gold", "positions": [OLD_POSITION_JSON]},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    loaded = load_positions(path)
    position = loaded.positions[0]

    assert position.name == "Балка двутавровая"
    assert position.qty_conflict is False
    assert position.quantity_by_source == {}
    assert position.flags == []


def test_old_json_without_sources_loads_with_defaults() -> None:
    position = Position.model_validate({"name": "Позиция"})

    assert position.sources == []
    assert position.flags == []
    assert position.quantity_by_source == {}


def test_unknown_flag_is_rejected() -> None:
    with pytest.raises(ValidationError):
        make_position(flags=["nope"])


def test_rejected_position_round_trip() -> None:
    rejected = RejectedPosition(
        position=make_position(category=Category.MATERIAL),
        reason="нет соответствия в эталонном листе",
    )

    restored = RejectedPosition.model_validate_json(rejected.model_dump_json())

    assert restored.reason == "нет соответствия в эталонном листе"
    assert restored.position.name == rejected.position.name
    assert restored.position.category is Category.MATERIAL


def test_node_detail_round_trip() -> None:
    detail = NodeDetail(
        node="Н-3",
        count=4.0,
        position=make_position(
            mark="Н-3",
            flags=["node_multiplied", "node_metal"],
            sources=[SourceRef(file="TECH/1.docx", sheet="КМ", ocr=True)],
        ),
    )

    restored = NodeDetail.model_validate_json(detail.model_dump_json())

    assert restored.node == "Н-3"
    assert restored.count == 4.0
    assert restored.position.flags == ["node_multiplied", "node_metal"]
    assert restored.position.sources[0].ocr is True
