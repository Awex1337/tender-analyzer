"""Тесты расширения схем: новые поля ``SourceRef`` и ``ExtractResult``."""

from __future__ import annotations

import json
from pathlib import Path

from tender.extract.base import ExtractResult
from tender.schema import Position, PositionList, SourceRef, load_positions, save_positions


def test_source_ref_defaults() -> None:
    """Новые поля ``SourceRef`` по умолчанию пусты, а ``ocr`` выключен."""
    source = SourceRef(file="чертёж.dwg")

    assert source.sheet_code is None
    assert source.sheet_title is None
    assert source.ocr is False


def test_source_ref_new_fields_round_trip(tmp_path: Path) -> None:
    """Новые поля переживают сохранение и загрузку, кириллица пишется как есть."""
    original = PositionList(
        tender="Тендер № 7",
        origin="pipeline",
        positions=[
            Position(
                name="Стальная балка",
                sources=[
                    SourceRef(
                        file="чертёж.dwg",
                        sheet="Лист1",
                        sheet_code="СП-101",
                        sheet_title="Спецификация оборудования",
                        ocr=True,
                    )
                ],
            )
        ],
    )
    target = tmp_path / "positions.json"

    save_positions(target, original)
    raw = target.read_text(encoding="utf-8")
    assert "Спецификация оборудования" in raw

    loaded = load_positions(target)
    assert loaded == original

    source = loaded.positions[0].sources[0]
    assert source.sheet_code == "СП-101"
    assert source.sheet_title == "Спецификация оборудования"
    assert source.ocr is True


def test_old_style_source_ref_json_loads(tmp_path: Path) -> None:
    """JSON без новых ключей загружается, отсутствующие поля получают дефолты."""
    target = tmp_path / "old.json"
    target.write_text(
        json.dumps(
            {
                "tender": "Тендер № 1",
                "origin": "gold",
                "positions": [
                    {
                        "name": "Кабель ВВГ 3х2.5",
                        "sources": [{"file": "смета.xlsx", "sheet": "Мат", "row": 4}],
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    loaded = load_positions(target)

    source = loaded.positions[0].sources[0]
    assert source.file == "смета.xlsx"
    assert source.sheet == "Мат"
    assert source.row == 4
    assert source.sheet_code is None
    assert source.sheet_title is None
    assert source.ocr is False


def test_extract_result_does_not_share_mutable_defaults() -> None:
    """У двух пустых ``ExtractResult`` списки и словарь не общие."""
    first = ExtractResult()
    second = ExtractResult()

    assert first.dismantled == []
    assert first.stats == {}
    assert first.dismantled is not second.dismantled
    assert first.stats is not second.stats

    first.dismantled.append(Position(name="Насос К-100"))
    first.stats["pages"] = 3

    assert second.dismantled == []
    assert second.stats == {}
