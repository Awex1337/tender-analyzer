"""Воркер очереди задач: каждая задача выполняется в отдельном процессе.

Задача запускается в новой сессии (`start_new_session=True`), поэтому
остановка убивает всю группу процессов — вместе с tesseract и soffice,
которых мог запустить сам воркер. Обработчик держит отметку активности
(`beat`) и при завершении помечает задачу `done`/`error`/`stopped`.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import datetime
from types import FrameType
from typing import Any

from tender.config import work_dir
from tender.jobs.queue import (
    State,
    beat,
    clear_beat,
    list_statuses,
    read_status,
    stop_requested,
    worker_alive,
    write_status,
)
from tender.storage_lock import storage_lock

JobCommand = Callable[[str], list[str]]

_GRACE = 5.0
_POLL = 0.5
_SIGNALS: tuple[int, ...] = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)


def job_command(job_id: str) -> list[str]:
    """Команда запуска задачи отдельным процессом."""
    return [sys.executable, "-m", "tender.cli", "job", "--id", job_id]


def _finish(job_id: str, state: State, error: str | None = None) -> None:
    """Записать итоговое состояние задачи."""
    status = read_status(job_id)
    status.state = state
    status.error = error
    status.finished_at = datetime.now()
    write_status(status)


def _kill(process: subprocess.Popen[Any], grace: float = _GRACE) -> None:
    """Остановить процесс и всю его группу процессов."""
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(grace)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()


def recover() -> None:
    """Пометить прерванные задачи: после перезапуска они уже не выполняются."""
    for status in list_statuses():
        if status.state == "running":
            _finish(status.id, "error", "обработка прервана")


def run_next(command: JobCommand = job_command, poll: float = _POLL) -> str | None:
    """Выполнить ближайшую задачу из очереди; вернуть её номер или None."""
    with storage_lock():
        queued = next((status for status in list_statuses() if status.state == "queued"), None)
        if queued is None:
            return None
        job_id, slug = queued.id, queued.slug

        status = read_status(job_id)
        status.state = "running"
        status.started_at = datetime.now()
        write_status(status)

    logs = work_dir(slug) / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    with (logs / "job.log").open("w", encoding="utf-8") as log:
        process = subprocess.Popen(
            command(job_id),
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            env={**os.environ, "PYTHONUNBUFFERED": "1"},
        )
        try:
            while process.poll() is None:
                beat()
                if stop_requested(job_id):
                    _kill(process)
                    _finish(job_id, "stopped")
                    return job_id
                time.sleep(poll)
        finally:
            # Выход из finally без печати: терминал может быть уже закрыт.
            if process.poll() is None:
                _kill(process)

    if read_status(job_id).state == "running":
        _finish(job_id, "error", f"обработка прервана, код {process.returncode}")
    return job_id


def _stop(signum: int, frame: FrameType | None) -> None:
    """Сигнал обработчика: сначала запретить сигналы, затем выйти.

    Порядок важен: при закрытии окна терминала приходят два сигнала подряд,
    и второй прервал бы блок finally, оставив задачу выполняться.
    """
    for sig in _SIGNALS:
        signal.signal(sig, signal.SIG_IGN)
    raise SystemExit(0)


def run_worker(once: bool = False, poll: float = _POLL) -> None:
    """Обслуживать очередь: по одной задаче или до её опустошения."""
    if worker_alive():
        raise ValueError("обработчик уже запущен")
    previous: dict[int, Any] = {}
    try:
        for sig in _SIGNALS:
            previous[sig] = signal.signal(sig, _stop)
        recover()
        while True:
            beat()
            if run_next(poll=poll) is None:
                if once:
                    return
                time.sleep(poll)
    finally:
        clear_beat()
        for sig, handler in previous.items():
            signal.signal(sig, handler)
