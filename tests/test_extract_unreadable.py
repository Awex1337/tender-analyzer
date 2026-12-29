"""Предупреждения извлечения называют каждый потерянный документ."""

from __future__ import annotations

from pathlib import Path

import openpyxl
import pytest
from record_helpers import bind_files, record, save_records

from tender.extract.run import run_extract
from tender.ingest.inventory import DocType

_VOR_WARNING = "ВОР.xlsx: лист «Титул»: не найдена строка заголовков ВОР"
_TZ_WARNING = "ТЗ.pdf: участвует, но не разбирается: TECH_PART, .pdf"


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Рабочая папка тендера ``t``: из документов извлекается только ВОР."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    folder = tmp_path / "work" / "t"
    documents = [
        record("План.dwg", DocType.UNKNOWN, relevant=False),
        record("ТЗ.pdf", DocType.TECH_PART),
        record("ВОР.xlsx", DocType.VOR),
        record("б.pdf", DocType.UNKNOWN, relevant=False),
    ]
    (folder / "files").mkdir(parents=True)
    for doc in documents:
        if doc.doc_type != DocType.VOR:
            (folder / "files" / doc.path).write_bytes(b"sample")
    book = openpyxl.Workbook()
    book.active.title = "Титул"
    book.active["A1"] = "текст"
    book.save(folder / "files" / "ВОР.xlsx")
    bind_files(folder, documents)
    save_records(folder, documents)
    return folder


def test_every_lost_document_is_named(work: Path) -> None:
    """Нечитаемые и неразбираемые документы попадают в предупреждения и отчёт."""
    assert run_extract("t").warnings == [
        "План.dwg: DWG не читается: приложите этот чертёж в PDF",
        _TZ_WARNING,
        _VOR_WARNING,
    ]
    assert f"- {_TZ_WARNING}" in (work / "extract_report.md").read_text(encoding="utf-8")


def test_single_document(work: Path) -> None:
    """При разборе одного документа об остальных не сообщается."""
    assert run_extract("t", only="ВОР.xlsx").warnings == [_VOR_WARNING]
