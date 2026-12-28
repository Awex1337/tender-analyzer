"""Очередь задач: папка JSON-файлов, без базы данных.

Каждая задача — это пара файлов ``{id}.job.json`` и ``{id}.status.json``
в каталоге ``<data_dir>/queue``; остановка — пустой файл ``{id}.stop``.
Любая запись идёт во временный файл ``{name}.tmp`` в том же каталоге
и затем атомарно переименовывается через ``os.replace``.
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, TypeVar

from pydantic import BaseModel

from tender.config import data_dir
from tender.storage_lock import storage_lock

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
    return data_dir() / "queue"


def _write_json(path: Path, payload: BaseModel | dict[str, Any]) -> None:
    """Записать JSON во временный файл и атомарно переименовать его."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    data = payload.model_dump(mode="json") if isinstance(payload, BaseModel) else payload
    tmp.write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    os.replace(tmp, path)


def _read_json(path: Path, model: type[ModelT]) -> ModelT:
    """Прочитать JSON-файл и проверить его моделью."""
    return model.model_validate(json.loads(path.read_text(encoding="utf-8")))


@storage_lock()
def submit(
    slug: str,
    steps: list[Step] | None = None,
    no_llm: bool = False,
    no_ocr: bool = False,
) -> Job:
    """Поставить задачу в очередь; возвращает описание задачи."""
    root = data_dir()
    trash = root / "trash"
    if trash.is_symlink() or (root / "tenders").is_symlink():
        raise ValueError("Каталог данных не должен быть ссылкой")
    if not (root / "tenders" / slug).exists() and any(
        path.name.startswith(f"{slug}__") for path in trash.glob("*")
    ):
        raise ValueError("Тендер удалён")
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
            result.append(_read_json(path, JobStatus))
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


def stop_and_wait(slug: str, timeout: float = 20.0, poll: float = 0.25) -> None:
    """Остановить задачу тендера и дождаться, пока она освободит его файлы.

    Если обработчик не запущен, задача уже не выполняется и просто помечается
    остановленной.

    Raises:
        ValueError: Задача не остановилась за ``timeout`` секунд.
    """
    deadline = time.monotonic() + timeout
    while (status := latest_status(slug)) is not None and status.active:
        if status.state == "running" and not worker_alive():
            status.state = "stopped"
            status.finished_at = datetime.now()
            write_status(status)
            return
        request_stop(status.id)
        if time.monotonic() > deadline:
            raise ValueError("Обработка ещё не остановилась. Подождите и повторите")
        time.sleep(poll)


def request_stop(job_id: str) -> None:
    """Запросить остановку задачи."""
    status = read_status(job_id)
    if status.state == "queued":
        status.state = "stopped"
        status.finished_at = datetime.now()
        write_status(status)
    elif status.state == "running":
        (queue_dir() / f"{job_id}.stop").touch()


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
