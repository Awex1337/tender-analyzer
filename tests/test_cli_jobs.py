"""Тесты команд очереди: ``worker --once`` и служебная ``job --id``."""

from __future__ import annotations

from pathlib import Path

import pytest
from docx import Document

from tender.jobs.queue import JobStatus, read_status, submit


def make_tender_doc(path: Path) -> Path:
    """Создать DOCX с таблицей позиций и вернуть путь к нему."""
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = Document()
    table = doc.add_table(rows=1, cols=3)
    for cell, text in zip(table.rows[0].cells, ("Наименование", "Ед. изм.", "Кол-во")):
        cell.text = text
    for name, unit, quantity in (
        ("Кабель ВВГнг 3х4", "м", "120"),
        ("Шкаф управления ШУ-1", "шт", "2"),
    ):
        cells = table.add_row().cells
        cells[0].text = name
        cells[1].text = unit
        cells[2].text = quantity
    doc.save(path)
    return path


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Каталог данных во временной папке."""
    root = tmp_path / "data"
    monkeypatch.setenv("TENDER_DATA_DIR", str(root))
    return root


def test_worker_once_processes_queue(data_dir: Path) -> None:
    """``worker --once`` разбирает и собирает пакет, помечая задачу ``done``."""
    make_tender_doc(data_dir / "tenders" / "t" / "raw" / "Техническая часть.docx")
    job = submit("t", no_llm=True, no_ocr=True)

    from tender.cli import main

    assert main(["worker", "--once"]) == 0

    status: JobStatus = read_status(job.id)
    assert status.state == "done"
    assert (data_dir / "work" / "t" / "result.json").is_file()
    log = (data_dir / "work" / "t" / "logs" / "job.log").read_text(encoding="utf-8")
    assert "Шаг: сборка" in log


def test_job_reports_error_for_missing_raw(data_dir: Path) -> None:
    """Задача без сырой папки падает, а ``job --id`` возвращает 1."""
    from tender.cli import main

    raw = data_dir / "tenders/t/raw"
    raw.mkdir(parents=True)
    job = submit("t", no_llm=True, no_ocr=True)
    raw.rmdir()
    assert main(["job", "--id", job.id]) == 1
    assert read_status(job.id).state == "error"
