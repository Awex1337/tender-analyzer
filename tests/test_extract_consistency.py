"""Опись и рабочие документы должны оставаться одним комплектом до записи позиций."""

import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import openpyxl
import pytest
from test_inventory_recovery import NAME, _bench, _write, package

from tender.cli import main
from tender.edits import AddedPosition, Edits, result_version, save_edits
from tender.ingest.pipeline import build_inventory
from tender.jobs import queue, worker
from tender.safe_store import EXTRACT, PENDING
from tender.schema import load_positions
from tender.trash import list_trash, restore_tender

EXTRACT_ARGS = ["extract", "--tender", "demo", "--no-llm", "--no-ocr"]


def _quantities(work, name="positions.json"):
    return [p.quantity for p in load_positions(work / name).positions]


def _check_positions(work, expected):
    assert _quantities(work) == expected
    book = openpyxl.load_workbook(work / "positions.xlsx", read_only=True)
    try:
        assert [row[3] for row in book["Мат"].iter_rows(min_row=2, values_only=True)] == expected
    finally:
        book.close()


def _snapshot(work):
    return {
        name: (work / name).read_bytes()
        for name in (*EXTRACT, PENDING, "result.json", "edits.json") if (work / name).is_file()
    }


@pytest.mark.parametrize("mode", ["cli", "queue"])
@pytest.mark.parametrize("case", ["matching", "no_sources", "changed"])
def test_old_inventory_without_raw_hashes(package, mode, case, capsys):
    raw, work = package
    _write(raw / NAME, 80)
    assert _bench().failed == 0
    save_edits(work / "edits.json", Edits(
        base=result_version(work / "result.json"), added=[AddedPosition(name="Шкаф", quantity=2, unit="шт")]
    ))
    path = work / "inventory.json"
    inv = json.loads(path.read_text())
    assert inv["rules_version"] == 18
    del inv["raw_hashes"]
    path.write_text(json.dumps(inv))
    before = _snapshot(work)
    if case == "changed":
        _write(work / "files" / NAME, 20)
    elif case == "no_sources":
        # Для отдельного извлечения достаточны сохранённые проверенные копии.
        (raw / NAME).unlink()
        if mode == "cli":
            raw.rmdir()
    capsys.readouterr()
    if mode == "cli":
        code = main(EXTRACT_ARGS)
        captured = capsys.readouterr()
        message = captured.out + captured.err
    else:
        job = queue.submit("demo", ["extract"], no_llm=True, no_ocr=True)
        assert worker.run_next(poll=0.02) == job.id
        status = queue.read_status(job.id)
        code = 0 if status.state == "done" else 1
        message = status.error or " ".join(status.warnings)
    _check_positions(work, [80])
    assert _quantities(work, "result.json") == [80]
    assert (work / "edits.json").read_bytes() == before["edits.json"]
    if case == "changed":
        assert code == 1 and "не совпадают с описью" in message
        assert _snapshot(work) == before
        assert _bench().failed == 0
        assert _quantities(work) == [80]
    else:
        warning = "актуальность" if case == "no_sources" else "нет списка исходных файлов"
        assert code == 0 and warning in message
        assert (work / PENDING).exists()


# В штатном дочернем процессе воркера публикуем сигнал перед чтением второго файла.
_CHILD = """
import sys, time
from pathlib import Path
from tender.jobs import runner
from tender.cli import main
root = Path(sys.argv[2])
write = runner.write_status
def pause(status):
    write(status)
    if status.doc_no == 2 and status.state == 'running' and not (root / 'ready').exists():
        (root / 'ready').touch()
        deadline = time.monotonic() + 30
        while not (root / 'resume').exists():
            if time.monotonic() > deadline:
                raise TimeoutError('resume')
            time.sleep(.02)
runner.write_status = pause
sys.exit(main(['job', '--id', sys.argv[1]]))
"""

# Отказ публикации JSON и первого шага отката оставляет новую папку при прежней описи.
_INGEST = """
import sys
from pathlib import Path
from tender.cli import main
from tender.config import work_dir
work = work_dir('demo')
rename, replace = Path.rename, Path.replace
def move(src, dst):
    if src == work / 'files' and dst.name == 'files':
        raise OSError('отказ отката')
    return rename(src, dst)
def publish(src, dst):
    if dst == work / 'inventory.json':
        raise OSError('отказ записи')
    return replace(src, dst)
if sys.argv[1] == 'interrupt':
    Path.rename, Path.replace = move, publish
sys.exit(main(['ingest', '--tender', 'demo']))
"""


def _ingest(mode):
    return subprocess.run([sys.executable, "-B", "-c", _INGEST, mode],
                          capture_output=True, text=True, timeout=10)


def _pair(raw, quantities):
    for i, quantity in enumerate(quantities, 1):
        _write(raw / f"Техническая часть {i}.docx", quantity)


@contextmanager
def _paused_worker(tmp_path, work):
    """Сигнал из дочернего процесса и ограниченное ожидание в обе стороны."""
    job = queue.submit("demo", ["extract"], no_llm=True, no_ocr=True)

    def command(job_id):
        return [sys.executable, "-B", "-c", _CHILD, job_id, str(tmp_path)]

    with ThreadPoolExecutor(max_workers=1) as pool:
        task = pool.submit(worker.run_next, command, 0.02)
        try:
            deadline = time.monotonic() + 12
            while not (tmp_path / "ready").exists():
                assert not task.done() and time.monotonic() < deadline, (work / "logs/job.log").read_text()
                time.sleep(0.02)
            yield job
        finally:
            (tmp_path / "resume").touch()
            if not task.done():
                try:
                    task.result(timeout=12)
                except TimeoutError:
                    queue.request_stop(job.id)
                    raise
        assert task.result() == job.id


@pytest.mark.parametrize("mode", ["normal", "interrupt"])
def test_ingest_between_documents(package, tmp_path, mode):
    raw, work = package
    _pair(raw, [20, 40])
    assert len(build_inventory(raw, work, "demo").documents) == 2
    _pair(raw, [80, 90])
    originals = {p: p.read_bytes() for p in raw.iterdir()}
    with _paused_worker(tmp_path, work) as job:
        attempt = _ingest(mode)

    status = queue.read_status(job.id)
    assert status.state == "done", status.error
    _check_positions(work, [20, 40])
    assert attempt.returncode == 1 and "занят" in attempt.stderr
    assert not (work / ".ingest-pending").exists()
    assert all(p.read_bytes() == content for p, content in originals.items())
    if mode == "interrupt":
        before = _snapshot(work)
        assert "отказ отката" in _ingest(mode).stderr
        assert (work / ".ingest-pending").is_dir()
        assert main(EXTRACT_ARGS) == 1
        assert _snapshot(work) == before
    assert _ingest("normal").returncode == 0
    assert main(EXTRACT_ARGS) == 0
    _check_positions(work, [80, 90])


def test_stop_and_other_tender_during_extraction(package, tmp_path):
    raw, work = package
    _pair(raw, [20, 40])
    build_inventory(raw, work, "demo")
    assert main(EXTRACT_ARGS) == 0
    previous = _snapshot(work)
    other = tmp_path / "tenders" / "other" / "raw"
    other.mkdir(parents=True)
    _write(other / NAME, 55)
    with _paused_worker(tmp_path, work):
        # Удаление вызывает штатную остановку и ждёт освобождения processing_lock.
        subprocess.run([sys.executable, "-B", "-c", """
from tender.cli import main
from tender.trash import delete_tender
assert main(['ingest', '--tender', 'other']) == 0
assert main(['extract', '--tender', 'other', '--no-ocr', '--no-llm']) == 0
delete_tender('demo')
"""], timeout=15, check=True)
    _check_positions(tmp_path / "work" / "other", [55])
    assert restore_tender(list_trash()[0].name) == "demo"
    assert _snapshot(work) == previous
    assert _ingest("normal").returncode == 0


def test_bench_holds_lock_through_publication(package, monkeypatch):
    from tender.extract import run

    raw, work = package
    _write(raw / NAME, 80)
    publish = run.publish
    attempts = []

    def try_rebuild(*args, **kwargs):
        attempts.append(_ingest("normal"))
        publish(*args, **kwargs)

    monkeypatch.setattr(run, "publish", try_rebuild)
    assert _bench().failed == 0
    assert len(attempts) == 1
    assert attempts[0].returncode == 1 and "занят" in attempts[0].stderr
    _check_positions(work, [80])
    assert _quantities(work, "result.json") == [80]
