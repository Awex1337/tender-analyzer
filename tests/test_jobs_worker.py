"""Тесты воркера очереди задач: запуск в отдельном процессе и остановка."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from tender.jobs import queue
from tender.jobs import worker

TENDER_DATA_DIR = "TENDER_DATA_DIR"

# Дочерний процесс игнорирует SIGTERM и записывает свой номер в файл.
CHILD_CODE = (
    "import os, signal, time\n"
    "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
    "open(os.environ['CHILD_PID_FILE'], 'w').write(str(os.getpid()))\n"
    "time.sleep(60)\n"
)

# Воркер подменяет run_next своей командой, чтобы задача была заметна тесту.
WORKER_CODE = """
import sys
import tender.jobs.worker as w

def child(job_id):
    return [sys.executable, '-c', {child_code}]

original = w.run_next
w.run_next = lambda poll=0.5: original(command=child, poll=poll)
w.run_worker()
"""


def _env(pid_file: Path) -> dict[str, str]:
    """Окружение с каталогом данных теста и файлом для номера дочернего процесса."""
    return {
        **os.environ,
        TENDER_DATA_DIR: str(Path(os.environ[TENDER_DATA_DIR])),
        "CHILD_PID_FILE": str(pid_file),
    }


def _pid_alive(pid: int) -> bool:
    """Существует ли процесс с данным номером."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _wait_until(predicate: Any, limit: float, step: float = 0.05) -> bool:
    """Ждать выполнения условия не дольше отведённого времени."""
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return predicate()


def test_job_exit_code_becomes_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Ненулевой код возврата задачи记: состояние error и этот же код."""
    monkeypatch.setenv(TENDER_DATA_DIR, str(tmp_path))
    (tmp_path / "tenders/test/raw").mkdir(parents=True)
    job = queue.submit("test")

    done = worker.run_next(command=lambda job_id: [sys.executable, "-c", "import os; os._exit(7)"])

    assert done == job.id
    status = queue.read_status(job.id)
    assert status.state == "error"
    assert status.error == "обработка прервана, код 7"


def test_stop_request_kills_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Запрос остановки убивает задачу и помечает её остановленной."""
    monkeypatch.setenv(TENDER_DATA_DIR, str(tmp_path))
    (tmp_path / "tenders/test/raw").mkdir(parents=True)
    job = queue.submit("test")
    timer = threading.Timer(1, queue.request_stop, [job.id])
    timer.start()
    started = time.monotonic()
    try:
        done = worker.run_next(
            command=lambda job_id: [sys.executable, "-c", "import time; time.sleep(60)"]
        )
    finally:
        timer.cancel()

    assert done == job.id
    assert time.monotonic() - started < 10
    assert queue.read_status(job.id).state == "stopped"


def test_recover_marks_running_as_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Восстановление помечает прерванные задачи ошибкой."""
    monkeypatch.setenv(TENDER_DATA_DIR, str(tmp_path))
    (tmp_path / "tenders/test/raw").mkdir(parents=True)
    job = queue.submit("test")
    status = queue.read_status(job.id)
    status.state = "running"
    queue.write_status(status)

    worker.recover()

    after = queue.read_status(job.id)
    assert after.state == "error"
    assert after.error == "обработка прервана"


def test_run_next_without_jobs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Пустая очередь: выполнять нечего."""
    monkeypatch.setenv(TENDER_DATA_DIR, str(tmp_path))

    assert worker.run_next() is None


def test_run_worker_refuses_second_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Свежая отметка живого воркера: второй обработчик не стартует."""
    monkeypatch.setenv(TENDER_DATA_DIR, str(tmp_path))
    queue.beat()
    path = queue.queue_dir() / queue.BEAT_NAME
    data = json.loads(path.read_text(encoding="utf-8"))
    data["pid"] = os.getppid()
    path.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(ValueError, match="обработчик уже запущен"):
        worker.run_worker(once=True)


def test_signals_kill_job_and_clear_beat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Сигналы обработчика убивают задачу и убирают отметку воркера."""
    monkeypatch.setenv(TENDER_DATA_DIR, str(tmp_path))
    (tmp_path / "tenders/test/raw").mkdir(parents=True)
    job = queue.submit("test")
    pid_file = tmp_path / "child.pid"
    # Команда задачи: процесс, который игнорирует SIGTERM и пишет свой номер.
    code = WORKER_CODE.format(child_code=repr(CHILD_CODE))

    process = subprocess.Popen([sys.executable, "-c", code], env=_env(pid_file))
    try:
        assert _wait_until(lambda: pid_file.exists() and pid_file.read_text().strip(), 20), (
            "дочерний процесс не стартовал"
        )
        child_pid = int(pid_file.read_text().strip())
        os.kill(process.pid, signal.SIGHUP)
        time.sleep(0.5)
        os.kill(process.pid, signal.SIGTERM)
        assert _wait_until(lambda: process.poll() is not None, 15), "воркер не завершился"
        assert _wait_until(lambda: not _pid_alive(child_pid), 3), "дочерний процесс жив"
        assert not (queue.queue_dir() / queue.BEAT_NAME).exists()
    finally:
        for proc in (process,):
            if proc.poll() is None:
                proc.kill()
                proc.wait()


@pytest.mark.parametrize("state", ["queued", "running"])
def test_old_job_without_tender(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: queue.State) -> None:
    """Устаревшая запись не создаёт рабочую папку и не останавливает очередь."""
    monkeypatch.setenv(TENDER_DATA_DIR, str(tmp_path))
    queue.write_status(queue.JobStatus(id="old", slug="gone", state=state))
    worker.recover()
    if state == "queued":
        assert worker.run_next() == "old"
    status = queue.read_status("old")
    assert status.state == "error" and "Тендер удалён" in (status.error or "")
    assert not (tmp_path / "work").exists()
    assert worker.run_next() is None
