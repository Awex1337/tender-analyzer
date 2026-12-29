"""Тесты воркера очереди на синтетическом тендере."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from docx import Document

from tender.jobs.queue import submit
from tender.jobs import runner
from tender.jobs.runner import run_job
from tender.llm.client import LLMUnavailable


def use_tmp_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Направить каталоги воркера во временный каталог теста.

    Подменяем ``data_dir`` в ``tender.config``: и ``runner``, и ``assemble``
    выводят свои пути (``work/<slug>``) из него.
    """
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    monkeypatch.setattr("tender.config.data_dir", lambda: tmp_path)
    for mod in (
        "tender.jobs.runner",
        "tender.ingest.pipeline",
        "tender.extract.run",
        "tender.assemble.pipeline",
    ):
        monkeypatch.setattr(f"{mod}.data_dir", lambda: tmp_path, raising=False)
        monkeypatch.setattr(
            f"{mod}.work_dir", lambda slug: tmp_path / "work" / slug, raising=False
        )
    assert runner.data_dir() == tmp_path
    assert runner.work_dir("t") == tmp_path / "work" / "t"


def make_tender_doc(raw_dir: Path) -> Path:
    """Создать техническую часть с одной таблицей 3x3."""
    raw_dir.mkdir(parents=True, exist_ok=True)
    path = raw_dir / "Техническая часть.docx"
    doc = Document()
    table = doc.add_table(rows=3, cols=3)
    rows = [
        ("Наименование", "Ед. изм.", "Кол-во"),
        ("Кабель ВВГнг 3х4", "м", "120"),
        ("Шкаф управления ШУ-1", "шт", "2"),
    ]
    for i, row in enumerate(rows):
        for j, value in enumerate(row):
            table.cell(i, j).text = value
    doc.save(path)
    return path


def forbidden_factory(*args: Any, **kwargs: Any) -> Any:
    """Фабрика, вызов которой означает ошибку теста."""
    raise AssertionError("фабрика не должна вызываться")


def test_run_job_done_and_result(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Синтетический тендер проходит все три шага."""
    use_tmp_data(tmp_path, monkeypatch)
    make_tender_doc(tmp_path / "tenders" / "t" / "raw")

    job = submit("t", no_llm=True, no_ocr=True)
    status = run_job(job.id, forbidden_factory, forbidden_factory)

    assert status.state == "done"
    assert status.error is None

    result = json.loads((tmp_path / "work" / "t" / "result.json").read_text(encoding="utf-8"))
    positions = result["positions"]
    assert len(positions) == 2
    assert [p["quantity"] for p in positions] == [120.0, 2.0]

    out = capsys.readouterr().out
    assert "Документ 1 из 1: Техническая часть.docx" in out


def test_run_job_error_without_raw(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Нет сырой папки — состояние ``error``, а не исключение."""
    use_tmp_data(tmp_path, monkeypatch)

    raw = tmp_path / "tenders/t/raw"
    raw.mkdir(parents=True)
    job = submit("t", no_llm=True, no_ocr=True)
    raw.rmdir()
    status = run_job(job.id, forbidden_factory, forbidden_factory)

    assert status.state == "error"
    assert status.error is not None
    assert "сырая папка не найдена" in status.error
    assert status.finished_at is not None
    capsys.readouterr()


def test_run_job_warns_once_when_llm_factory_returns_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Фабрика вернула ``None`` — предупреждение ровно одно."""
    use_tmp_data(tmp_path, monkeypatch)
    make_tender_doc(tmp_path / "tenders" / "t" / "raw")

    job = submit("t", no_llm=False, no_ocr=True)
    status = run_job(job.id, lambda slug: None, forbidden_factory)

    assert status.state == "done"
    assert status.warnings.count("модель недоступна, обработка идёт без неё") == 1
    capsys.readouterr()


def test_run_job_warns_once_when_llm_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``ping()`` бросает ``LLMUnavailable`` — предупреждение ровно одно."""
    use_tmp_data(tmp_path, monkeypatch)
    make_tender_doc(tmp_path / "tenders" / "t" / "raw")

    class DeadLLM:
        calls = 0

        def ping(self) -> None:
            raise LLMUnavailable("нет доступа")

    job = submit("t", no_llm=False, no_ocr=True)
    status = run_job(job.id, lambda slug: DeadLLM(), forbidden_factory)

    assert status.state == "done"
    assert status.warnings.count("модель недоступна, обработка идёт без неё") == 1
    capsys.readouterr()


def test_repeat_job_rebuilds_old_inventory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tender.ingest.classify import RULES_VERSION
    from tender.ingest.inventory import load_inventory, save_inventory

    use_tmp_data(tmp_path, monkeypatch)
    make_tender_doc(tmp_path / "tenders" / "t" / "raw")
    path = tmp_path / "work" / "t" / "inventory.json"
    for attempt in range(2):
        job = submit("t", no_llm=True, no_ocr=True)
        assert run_job(job.id, forbidden_factory, forbidden_factory).state == "done"
        inv = load_inventory(path)
        assert inv.rules_version == RULES_VERSION and inv.documents
        if attempt == 0:
            inv.rules_version = 15
            inv.documents.clear()
            save_inventory(inv, path)


def test_extract_only_warns_without_rebuilding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tender.ingest.inventory import save_inventory

    use_tmp_data(tmp_path, monkeypatch)
    raw = tmp_path / "tenders" / "t" / "raw"
    make_tender_doc(raw)
    work = tmp_path / "work" / "t"
    inv = runner.build_inventory(raw, work, "t")
    inv.rules_version = 17
    path = work / "inventory.json"
    save_inventory(inv, path)
    before = path.read_bytes()
    job = submit("t", ["extract"], no_llm=True, no_ocr=True)
    status = run_job(job.id, forbidden_factory, forbidden_factory)
    assert status.state == "done" and any("другой версии" in w for w in status.warnings)
    assert path.read_bytes() == before
