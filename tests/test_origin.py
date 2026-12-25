"""Откуда строка: из технического задания или только из других документов."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from tender.ingest.inventory import DocType, DocumentRecord, Inventory, save_inventory
from tender.origin import Origin, TechFiles, load_tech_files, position_origin
from tender.schema import Position, SourceRef


def _position(*files: str) -> Position:
    return Position(name="Кабель", sources=[SourceRef(file=file) for file in files])


def test_one_place_in_tech_part_is_enough() -> None:
    """Строка есть и там и там: она из технического задания."""
    tech = TechFiles(frozenset({"т.docx"}))
    assert position_origin(_position("ч.pdf", "т.docx"), tech) is Origin.TECH
    assert position_origin(_position("ч.pdf"), tech) is Origin.OTHER
    assert position_origin(_position(), tech) is Origin.MANUAL


def test_tech_files_from_inventory(tmp_path: Path) -> None:
    """Файлы берутся из описи по типу; без описи ничего не утверждается."""
    assert load_tech_files(tmp_path) == TechFiles(known=False)
    documents = [
        DocumentRecord(path=path, ext=Path(path).suffix, size=1, sha256=path, doc_type=kind)
        for path, kind in (
            ("т.docx", DocType.TECH_PART),
            ("ч.pdf", DocType.SPEC_DRAWING),
            ("о.docx", DocType.QUESTIONNAIRE),
        )
    ]
    save_inventory(
        Inventory(tender="t", created_at=datetime.now(), documents=documents),
        tmp_path / "inventory.json",
    )
    tech = load_tech_files(tmp_path)
    assert tech.paths == {"т.docx"}
    assert tech.found
