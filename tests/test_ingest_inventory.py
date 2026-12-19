"""Тесты моделей описи пакета тендера."""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from tender.ingest.inventory import (
    DocType,
    DocumentRecord,
    Inventory,
    load_inventory,
    save_inventory,
    sha256_file,
)


def _record(**overrides: object) -> DocumentRecord:
    """Запись описи с переопределением отдельных полей."""
    payload: dict[str, object] = {
        "path": "files/vor.pdf",
        "ext": ".pdf",
        "size": 10,
        "sha256": "0" * 64,
    }
    payload.update(overrides)
    return DocumentRecord.model_validate(payload)


def test_doc_type_values_equal_names() -> None:
    assert DocType("VOR") is DocType.VOR
    assert DocType.VOR.value == "VOR"
    assert DocType.TECH_PART.value == "TECH_PART"
    assert DocType.UNKNOWN.value == "UNKNOWN"


def test_document_record_defaults() -> None:
    record = _record()

    assert record.pages is None
    assert record.has_text_layer is None
    assert record.scan_pages == []
    assert record.mojibake_ratio is None
    assert record.needs_encoding_fix is False
    assert record.doc_type is DocType.UNKNOWN
    assert record.doc_type_reason == ""
    assert record.relevant is False
    assert record.duplicate_of is None
    assert record.duplicate_reason is None
    assert record.converted_from is None
    assert record.converted_to is None
    assert record.status == "ok"
    assert record.warnings == []


def test_document_record_lists_are_not_shared() -> None:
    first = _record()
    second = _record()

    first.scan_pages.append(3)
    first.warnings.append("нет текстового слоя")

    assert second.scan_pages == []
    assert second.warnings == []
    assert first.scan_pages is not second.scan_pages
    assert first.warnings is not second.warnings


def test_document_record_rejects_unknown_duplicate_reason() -> None:
    with pytest.raises(ValidationError):
        _record(duplicate_reason="other")


def test_save_and_load_round_trip(tmp_path: Path) -> None:
    target = tmp_path / "out" / "inventory.json"
    inv = Inventory(
        tender="Тендер-1",
        created_at=datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
        documents=[
            _record(
                path="папка/ТЧЗД.docx",
                ext=".docx",
                size=2048,
                sha256="a" * 64,
                pages=12,
                has_text_layer=True,
                scan_pages=[4, 7],
                mojibake_ratio=0.0,
                needs_encoding_fix=False,
                doc_type=DocType.TECH_PART,
                doc_type_reason="есть ТЗ",
                relevant=True,
                duplicate_of="files/vor.pdf",
                duplicate_reason="same_doc_other_format",
                converted_from="files/ТЧЗД.doc",
                converted_to="files/ТЧЗД.docx",
                status="not_converted",
                warnings=["нечитаемая колонка"],
            )
        ],
        warnings=["пакет распакован частично"],
    )

    save_inventory(inv, target)
    loaded = load_inventory(target)

    assert loaded == inv
    assert loaded.tender == "Тендер-1"
    assert loaded.documents[0].path == "папка/ТЧЗД.docx"
    assert loaded.documents[0].doc_type is DocType.TECH_PART
    assert loaded.documents[0].duplicate_reason == "same_doc_other_format"
    assert loaded.documents[0].status == "not_converted"
    assert loaded.warnings == ["пакет распакован частично"]


def test_saved_json_keeps_cyrillic(tmp_path: Path) -> None:
    target = tmp_path / "inventory.json"
    inv = Inventory(
        tender="Тендер-1",
        created_at=datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
        documents=[_record(path="папка/ТЧЗД.docx")],
    )

    save_inventory(inv, target)
    raw = target.read_text(encoding="utf-8")

    assert "папка/ТЧЗД.docx" in raw
    assert "\\u04" not in raw


def test_sha256_file_matches_hashlib(tmp_path: Path) -> None:
    data = b"tender\x00\xd0\xbf\xd0\xb0\xd0\xba\xd0\xb5\xd1\x82" * 100_000
    source = tmp_path / "package.bin"
    source.write_bytes(data)

    assert sha256_file(source) == hashlib.sha256(data).hexdigest()
