"""Очередь задач: папка JSON-файлов, без базы данных.

Каждая задача — это пара файлов ``{id}.job.json`` и ``{id}.status.json``
в каталоге ``<data_dir>/queue``; остановка — пустой файл ``{id}.stop``.
Любая запись идёт в уникальный временный файл в том же каталоге
и затем атомарно переименовывается через ``os.replace``.
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Literal, TypeVar

from pydantic import BaseModel

from tender.config import data_dir
from tender.storage_lock import active_folder, processing_lock, storage_lock

Step = Literal["ingest", "extract", "assemble"]
State = Literal["queued", "running", "done", "error", "stopped"]

ALL_STEPS: list[Step] = ["ingest", "extract", "assemble"]

BEAT_NAME = "worker.json"

ModelT = TypeVar("ModelT", bound=BaseModel)


class Job(BaseModel):
    """Задача на обработку одного тендера."""

    id: str
    slug: str
    steps: list[Step] = ALL_STEPS
    no_llm: bool = False
    no_ocr: bool = False


class JobStatus(BaseModel):
    """Текущее состояние задачи."""

    id: str
    slug: str
    state: State = "queued"
    step: str | None = None
    doc: str | None = None
    doc_no: int = 0
    doc_total: int = 0
    llm_calls: int = 0
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error: str | None = None
    warnings: list[str] = []
    steps: list[Step] = ALL_STEPS

    @property
    def active(self) -> bool:
        """Ждёт ли задача очереди или уже выполняется."""
        return self.state in ("queued", "running")

    @property
    def check_only(self) -> bool:
        """Задача только проверяет состав пакета и перечень не собирает."""
        return self.steps == ["ingest"]


def queue_dir() -> Path:
    """Каталог очереди задач."""
    folder = data_dir() / "queue"
    if folder.is_symlink():
        raise ValueError("Папка очереди не должна быть ссылкой")
    return folder


def _publish(path: Path, text: str) -> None:
    """Не открывать существующий файл на запись, включая ссылки и флаги остановки."""
    if path.parent != queue_dir():
        raise ValueError("Недопустимый путь файла очереди")
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(
        mode="w", dir=path.parent, encoding="utf-8", delete_on_close=False
    ) as tmp:
        tmp.write(text)
        tmp.close()
        os.replace(tmp.name, path)


def _write_json(path: Path, payload: BaseModel | dict[str, Any]) -> None:
    """Опубликовать JSON атомарно."""
    data = payload.model_dump(mode="json") if isinstance(payload, BaseModel) else payload
    _publish(path, json.dumps(data, ensure_ascii=False, indent=2))


def _read_json(path: Path, model: type[ModelT]) -> ModelT:
    """Прочитать JSON-файл и проверить его моделью."""
    if path.parent != queue_dir() or path.is_symlink():
        raise ValueError("Недопустимый путь файла очереди")
    return model.model_validate(json.loads(path.read_text(encoding="utf-8")))


@storage_lock()
def submit(
    slug: str,
    steps: list[Step] | None = None,
    no_llm: bool = False,
    no_ocr: bool = False,
) -> Job:
    """Поставить задачу в очередь; возвращает описание задачи."""
    if (data_dir() / "trash").is_symlink():
        raise ValueError("Папка корзины не должна быть ссылкой")
    active_folder(slug)
    for status in list_statuses():
        if status.slug == slug and status.state in ("queued", "running"):
            raise ValueError(f"тендер {slug} уже обрабатывается")

    job_id = f"{datetime.now():%Y%m%d-%H%M%S-%f}-{slug}"
    job = Job(
        id=job_id,
        slug=slug,
        steps=list(steps) if steps else list(ALL_STEPS),
        no_llm=no_llm,
        no_ocr=no_ocr,
    )
    _write_json(queue_dir() / f"{job_id}.job.json", job)
    write_status(JobStatus(id=job_id, slug=slug, steps=job.steps))
    return job


def read_job(job_id: str) -> Job:
    """Прочитать описание задачи."""
    return _read_json(queue_dir() / f"{job_id}.job.json", Job)


def read_status(job_id: str) -> JobStatus:
    """Прочитать состояние задачи."""
    return _read_json(queue_dir() / f"{job_id}.status.json", JobStatus)


def write_status(status: JobStatus) -> None:
    """Сохранить состояние задачи."""
    _write_json(queue_dir() / f"{status.id}.status.json", status)


def list_statuses() -> list[JobStatus]:
    """Состояния всех задач, отсортированные по имени файла."""
    folder = queue_dir()
    if not folder.is_dir():
        return []
    result: list[JobStatus] = []
    for path in sorted(folder.glob("*.status.json")):
        try:
            status = _read_json(path, JobStatus)
            if path.name == f"{status.id}.status.json":
                result.append(status)
        except (OSError, ValueError):
            continue
    return result


def latest_status(slug: str) -> JobStatus | None:
    """Последнее состояние задачи данного тендера."""
    found: JobStatus | None = None
    for status in list_statuses():
        if status.slug == slug:
            found = status
    return found


def latest_processing(slug: str) -> JobStatus | None:
    """Последняя обработка тендера; проверки состава не считаются."""
    found: JobStatus | None = None
    for status in list_statuses():
        if status.slug == slug and not status.check_only:
            found = status
    return found


def forget_jobs(slug: str) -> None:
    """Стереть законченные задачи тендера, чтобы его имя можно было занять заново."""
    for status in list_statuses():
        if status.slug == slug and not status.active:
            for ending in ("job.json", "stop", "status.json"):
                (queue_dir() / f"{status.id}.{ending}").unlink(missing_ok=True)


@storage_lock()
def stop_and_wait(slug: str, timeout: float = 20.0, poll: float = 0.25) -> None:
    """Остановить задачу тендера и дождаться, пока она освободит его файлы.

    Вызов из удаления держит storage_lock и не даёт взять новую задачу.
    Дескриптор папки остаётся у воркера и дочернего процесса до их выхода.
    """
    deadline = time.monotonic() + timeout
    while True:
        with processing_lock(slug) as free:
            status = latest_status(slug)
            if free is not None:
                if status is None or not status.active:
                    return
                if status.state == "running" and not worker_alive():
                    status.state = "stopped"
                    status.finished_at = datetime.now()
                    write_status(status)
                    return
        if status is not None and status.active:
            request_stop(status.id)
        if time.monotonic() >= deadline:
            raise ValueError("Обработка ещё не остановилась. Подождите и повторите")
        time.sleep(poll)


@storage_lock()
def request_stop(job_id: str) -> None:
    """Запросить остановку задачи."""
    status = read_status(job_id)
    if status.state == "queued":
        status.state = "stopped"
        status.finished_at = datetime.now()
        write_status(status)
    elif status.state == "running":
        _publish(queue_dir() / f"{job_id}.stop", "")


def stop_requested(job_id: str) -> bool:
    """Запрошена ли остановка задачи."""
    return (queue_dir() / f"{job_id}.stop").exists()


def beat() -> None:
    """Отметить активность воркера."""
    _write_json(queue_dir() / BEAT_NAME, {"pid": os.getpid(), "time": time.time()})


def clear_beat() -> None:
    """Удалить отметку воркера, если она записана этим процессом."""
    path = queue_dir() / BEAT_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if isinstance(data, dict) and data.get("pid") == os.getpid():
        path.unlink(missing_ok=True)


def worker_alive(max_age: float = 15.0) -> bool:
    """Есть ли живой воркер: свежая отметка и существующий процесс."""
    path = queue_dir() / BEAT_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict):
        return False
    pid, stamp = data.get("pid"), data.get("time")
    if not isinstance(pid, int) or not isinstance(stamp, (int, float)):
        return False
    if time.time() - float(stamp) > max_age:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True
