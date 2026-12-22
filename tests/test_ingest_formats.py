"""Нечитаемые форматы: объяснение и предупреждение в описи."""

from __future__ import annotations

from pathlib import Path

import pytest
from record_helpers import make_docx

from tender.ingest.formats import unreadable_text
from tender.ingest.inventory import DocType
from tender.ingest.pipeline import build_inventory

_DWG_TEXT = "DWG не читается: приложите этот чертёж в PDF"


@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("Том/План.DWG", _DWG_TEXT),
        ("фото.JPG", "формат .jpg не читается"),
        ("README", "файл без расширения не читается"),
    ],
)
def test_unreadable(path: str, text: str) -> None:
    """Для нечитаемого файла есть причина."""
    assert unreadable_text(path) == text


@pytest.mark.parametrize(
    "ext",
    ["pdf", "docx", "xlsx", "xlsm", "doc", "rtf", "odt", "xls", "ods", "zip", "rar", "7z"],
)
def test_readable(ext: str) -> None:
    """Читаемые, конвертируемые форматы и архивы причины не имеют."""
    assert unreadable_text(f"а.{ext}") is None


@pytest.mark.parametrize("path", ["Thumbs.db", "Том/~$а.tmp"])
def test_service_file_is_not_reported(path: str) -> None:
    """О служебных файлах не сообщается."""
    assert unreadable_text(path) is None


def test_inventory(tmp_path: Path) -> None:
    """DWG остаётся в описи с объяснением, служебный файл в неё не попадает."""
    raw = tmp_path / "raw"
    raw.mkdir()
    make_docx(raw / "Письмо.docx", "текст")
    (raw / "План.dwg").write_bytes(b"1")
    (raw / "Thumbs.db").write_bytes(b"1")

    documents = {
        item.path: item for item in build_inventory(raw, tmp_path / "work", "t").documents
    }
    assert set(documents) == {"Письмо.docx", "План.dwg"}
    assert documents["План.dwg"].warnings == [_DWG_TEXT]
    assert documents["План.dwg"].doc_type == DocType.UNKNOWN
    assert documents["Письмо.docx"].warnings == []
