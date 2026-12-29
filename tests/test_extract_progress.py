"""Прогон разбора сообщает ход работы и умеет проверить поддержку типа документа."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from openpyxl import Workbook
from record_helpers import bind_files

from tender.extract.run import is_supported, run_extract
from tender.ingest.inventory import DocType, DocumentRecord, Inventory, save_inventory


def _record(path: str, relevant: bool = True) -> DocumentRecord:
    """Запись описи документа ``path``; тип UNKNOWN, поэтому разбор не требуется."""
    return DocumentRecord(
        path=path,
        ext=".pdf",
        size=1,
        sha256="x",
        doc_type=DocType.UNKNOWN,
        relevant=relevant,
    )


def _make_inventory(data: Path, monkeypatch: pytest.MonkeyPatch, records: list[DocumentRecord]) -> None:
    """Записать опись тендера ``t`` в рабочий каталог под ``TENDER_DATA_DIR``."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(data))
    wd = data / "work" / "t"
    files = wd / "files"
    files.mkdir(parents=True)
    for doc in records:
        if doc.ext == ".xlsx":
            Workbook().save(files / doc.path)
        else:
            (files / doc.path).write_bytes(b"sample")
    bind_files(wd, records)
    save_inventory(
        Inventory(tender="t", created_at=datetime.now(), documents=records),
        wd / "inventory.json",
    )


def test_run_extract_reports_progress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Прогресс идёт по разбираемым документам: нерелевантный документ пропускается."""
    _make_inventory(
        tmp_path,
        monkeypatch,
        [_record("а.pdf"), _record("б.pdf", relevant=False), _record("в.pdf")],
    )
    calls: list[tuple[int, int, str]] = []

    summary = run_extract("t", on_progress=lambda n, total, path: calls.append((n, total, path)))

    assert calls == [(1, 2, "а.pdf"), (2, 2, "в.pdf")]
    assert summary.positions == 0


def test_run_extract_progress_with_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """С ``only`` разбирается один документ, и знаменатель прогресса равен 1."""
    calls: list[tuple[int, int, str]] = []

    record = _record("в.xlsx").model_copy(update={"doc_type": DocType.VOR, "ext": ".xlsx"})
    _make_inventory(tmp_path, monkeypatch, [_record("а.pdf"), _record("б.pdf"), record])
    run_extract("t", only="в.xlsx", on_progress=lambda n, total, path: calls.append((n, total, path)))

    assert calls == [(1, 1, "в.xlsx")]


def test_run_extract_without_on_progress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Без ``on_progress`` прогон работает как раньше."""
    _make_inventory(tmp_path, monkeypatch, [_record("а.pdf"), _record("в.pdf")])

    summary = run_extract("t")

    assert summary.positions == 0
    assert summary.report == ["а.pdf: тип документа не поддерживается", "в.pdf: тип документа не поддерживается"]


@pytest.mark.parametrize(
    ("doc_type", "ext", "expected"),
    [
        (DocType.VOR, ".xlsx", True),
        (DocType.VOR, ".xlsm", True),
        (DocType.VOR, ".pdf", True),
        (DocType.VOR, ".docx", False),
        (DocType.TECH_PART, ".docx", True),
        (DocType.TECH_PART, ".pdf", False),
        (DocType.SPEC_DRAWING, ".pdf", True),
        (DocType.SPEC_DRAWING, ".docx", True),
        (DocType.QUESTIONNAIRE, ".pdf", True),
        (DocType.QUESTIONNAIRE, ".docx", False),
        (DocType.UNKNOWN, ".pdf", False),
    ],
)
def test_is_supported(doc_type: DocType, ext: str, expected: bool) -> None:
    """Поддержка пары «тип, расширение» совпадает с наличием экстрактора."""
    assert is_supported(doc_type, ext) is expected
