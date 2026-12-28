"""Тесты очереди задач: файлы, дедупликация по тендеру, остановка, воркер."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tender.jobs import queue


@pytest.fixture
def qdir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Каталог очереди во временной папке."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    for slug in ("tender-a", "tender-b"):
        (tmp_path / "tenders" / slug / "raw").mkdir(parents=True)
    return queue.queue_dir()


def test_submit_writes_job_and_status(qdir: Path) -> None:
    job = queue.submit("tender-a")

    assert (qdir / f"{job.id}.job.json").is_file()
    assert (qdir / f"{job.id}.status.json").is_file()
    assert list(qdir.glob("*.tmp")) == []

    assert queue.read_job(job.id) == job
    status = queue.read_status(job.id)
    assert status.state == "queued"
    assert status.slug == "tender-a"
    assert job.steps == ["ingest", "extract", "assemble"]


def test_second_submit_same_slug_raises(qdir: Path) -> None:
    job = queue.submit("tender-a")
    with pytest.raises(ValueError, match="тендер tender-a уже обрабатывается"):
        queue.submit("tender-a")

    status = queue.read_status(job.id)
    status.state = "done"
    queue.write_status(status)

    again = queue.submit("tender-a")
    assert again.id != job.id


def test_list_statuses_keeps_submission_order(qdir: Path) -> None:
    first = queue.submit("tender-a")
    second = queue.submit("tender-b")

    assert [s.id for s in queue.list_statuses()] == [first.id, second.id]
    assert queue.latest_status("tender-b") == queue.read_status(second.id)
    assert queue.latest_status("tender-c") is None


def test_request_stop_queued(qdir: Path) -> None:
    job = queue.submit("tender-a")

    queue.request_stop(job.id)

    status = queue.read_status(job.id)
    assert status.state == "stopped"
    assert status.finished_at is not None
    assert queue.stop_requested(job.id) is False


def test_request_stop_running_creates_flag(qdir: Path) -> None:
    job = queue.submit("tender-a")
    status = queue.read_status(job.id)
    status.state = "running"
    queue.write_status(status)

    queue.request_stop(job.id)

    assert queue.stop_requested(job.id) is True
    assert queue.read_status(job.id).state == "running"


def test_beat_and_clear_beat(qdir: Path) -> None:
    assert queue.worker_alive() is False

    queue.beat()
    assert queue.worker_alive() is True

    queue.clear_beat()
    assert queue.worker_alive() is False


def test_worker_alive_false_for_finished_process(qdir: Path) -> None:
    proc = subprocess.Popen([sys.executable, "-c", ""])
    proc.wait()

    queue._write_json(qdir / "worker.json", {"pid": proc.pid, "time": time.time()})

    assert queue.worker_alive() is False


def test_worker_alive_false_for_old_beat(qdir: Path) -> None:
    queue._write_json(
        qdir / "worker.json", {"pid": os.getpid(), "time": time.time() - 60}
    )

    assert queue.worker_alive() is False


def test_worker_alive_false_for_broken_json(qdir: Path) -> None:
    qdir.mkdir(parents=True, exist_ok=True)
    (qdir / "worker.json").write_text("{не json", encoding="utf-8")

    assert queue.worker_alive() is False


@pytest.mark.parametrize("level", ["tenders", "tenders/tender-a", "tenders/tender-a/raw"])
def test_submit_refuses_linked_tender(qdir: Path, level: str) -> None:
    link = qdir.parent / level
    outside = qdir.parent / "outside"
    link.rename(outside)
    link.symlink_to(outside)
    with pytest.raises(ValueError, match="недоступен"):
        queue.submit("tender-a")
    assert not qdir.exists() and not (qdir.parent / "work").exists()


def test_submit_refuses_linked_trash(qdir: Path) -> None:
    (qdir.parent / "trash").symlink_to(qdir.parent / "outside")
    with pytest.raises(ValueError, match="ссылкой"):
        queue.submit("tender-a")
    assert not qdir.exists()


def test_failed_status_publication(qdir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """При сбое публикации прежний статус цел, временный файл убран."""
    job = queue.submit("tender-a")
    before = {p.name: p.read_bytes() for p in qdir.iterdir()}

    def fail(source: str, target: Path) -> None:
        raise OSError("диск")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError, match="диск"):
        queue.request_stop(job.id)
    assert {p.name: p.read_bytes() for p in qdir.iterdir()} == before
    assert queue.read_status(job.id).state == "queued"
