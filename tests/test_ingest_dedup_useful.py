"""Дубли: из двух копий остаётся та, которую программа разберёт."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from ingest_helpers import make_pdf
from record_helpers import make_docx, record

from tender.ingest.dedup import mark_duplicates
from tender.ingest.inventory import DocumentRecord
from tender.ingest.pipeline import build_inventory


def test_without_check_better_format_wins() -> None:
    """Без проверки порядок прежний: выигрывает лучший формат."""
    records = [record("Спецификация.docx"), record("Спецификация.pdf")]
    mark_duplicates(records)
    assert records[0].duplicate_of is None
    assert records[1].duplicate_of == "Спецификация.docx"


def test_useful_format_wins() -> None:
    """Разбираемый PDF важнее неразбираемого Word."""
    records = [record("Спецификация.docx"), record("Спецификация.pdf")]
    mark_duplicates(records, lambda item: item.ext == ".pdf")
    assert records[0].duplicate_of == "Спецификация.pdf"
    assert records[1].duplicate_of is None


def test_useful_name_wins_for_same_file() -> None:
    """Один файл под двумя именами: остаётся имя, по которому он разбирается."""
    records = [record("А.pdf", sha256="1"), record("Б.pdf", sha256="1")]
    mark_duplicates(records, lambda item: item.path == "Б.pdf")
    assert records[0].duplicate_of == "Б.pdf"
    assert records[1].duplicate_of is None


@pytest.fixture
def documents(tmp_path: Path) -> dict[str, DocumentRecord]:
    """Опись папки с тремя парами копий."""
    raw = tmp_path / "raw"
    raw.mkdir()
    make_docx(raw / "План расположения.docx", "a")
    make_pdf(raw / "План расположения.pdf", ["plan a"])
    make_docx(raw / "ОЛ шкаф управления.docx", "b")
    make_pdf(raw / "ОЛ шкаф управления.pdf", ["plan b"])
    make_pdf(raw / "Документ.pdf", ["plan c"])
    shutil.copy(raw / "Документ.pdf", raw / "Схема шкафа.pdf")
    inventory = build_inventory(raw, tmp_path / "work", "t")
    return {item.path: item for item in inventory.documents}


@pytest.mark.parametrize(
    ("kept", "dropped"),
    [
        ("План расположения.pdf", "План расположения.docx"),
        ("ОЛ шкаф управления.pdf", "ОЛ шкаф управления.docx"),
        ("Схема шкафа.pdf", "Документ.pdf"),
    ],
)
def test_inventory_keeps_parsable_copy(
    documents: dict[str, DocumentRecord], kept: str, dropped: str
) -> None:
    """В описи участвует копия, которую программа разбирает."""
    assert documents[kept].relevant
    assert documents[kept].duplicate_of is None
    assert not documents[dropped].relevant
    assert documents[dropped].duplicate_of == kept
