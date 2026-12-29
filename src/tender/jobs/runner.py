"""Воркер очереди: прогон задачи по шагам опись → извлечение → сборка."""

from __future__ import annotations

import traceback
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from tender.assemble.pipeline import run_assemble
from tender.config import data_dir, work_dir
from tender.extract.run import run_extract
from tender.ingest.inventory import load_inventory
from tender.ingest.pipeline import build_inventory, inventory_warning
from tender.jobs.queue import Job, JobStatus, read_job, read_status, write_status
from tender.llm.client import LLMUnavailable
from tender.used_documents import save_used

STEP_TITLES: dict[str, str] = {
    "ingest": "Шаг: опись",
    "extract": "Шаг: извлечение",
    "assemble": "Шаг: сборка",
}

NO_LLM_WARNING = "модель недоступна, обработка идёт без неё"


def _raw_dir(slug: str) -> Path:
    """Каталог с сырыми файлами тендера."""
    return data_dir() / "tenders" / slug / "raw"


def _say(text: str) -> None:
    """Строка журнала со временем."""
    print(f"{datetime.now():%H:%M:%S}  {text}")


def _ensure_llm(
    slug: str,
    job: Job,
    make_llm: Callable[[str], Any],
    cache: dict[str, Any],
) -> Any:
    """Создать клиент модели один раз на задачу; при недоступности — ``None``."""
    if job.no_llm:
        return None
    if not cache:
        llm = make_llm(slug)
        if llm is not None:
            try:
                llm.ping()
            except LLMUnavailable:
                llm = None
        cache["llm"] = llm
    return cache["llm"]


def run_job(
    job_id: str,
    make_llm: Callable[[str], Any],
    make_ocr: Callable[[], Any],
) -> JobStatus:
    """Прогнать задачу по всем её шагам; возвращает итоговое состояние."""
    job: Job = read_job(job_id)
    status: JobStatus = read_status(job_id)
    status.state = "running"
    status.started_at = datetime.now()
    write_status(status)

    llm_cache: dict[str, Any] = {}
    warned = False
    rebuilt = False

    try:
        for step in job.steps:
            status.step = step
            status.doc = None
            status.doc_no = 0
            status.doc_total = 0
            write_status(status)
            _say(STEP_TITLES.get(step, f"Шаг: {step}"))

            if step == "ingest":
                summary = build_inventory(_raw_dir(job.slug), work_dir(job.slug), job.slug)
                rebuilt = True
            elif step == "extract":
                if not rebuilt:
                    inv = load_inventory(work_dir(job.slug) / "inventory.json")
                    warning = inventory_warning(inv, _raw_dir(job.slug), work_dir(job.slug))
                    if warning:
                        status.warnings.append(warning)
                        _say(warning)
                llm = _ensure_llm(job.slug, job, make_llm, llm_cache)
                if llm is None and not job.no_llm and not warned:
                    warned = True
                    status.warnings.append(NO_LLM_WARNING)
                ocr = None if job.no_ocr else make_ocr()

                def on_progress(number: int, total: int, path: str) -> None:
                    """Записать прогресс по документу и показать его."""
                    status.doc = path
                    status.doc_no = number
                    status.doc_total = total
                    status.llm_calls = getattr(llm, "calls", 0)
                    write_status(status)
                    _say(f"Документ {number} из {total}: {path}")

                summary = run_extract(
                    job.slug, llm, ocr=ocr, on_progress=on_progress
                )
            elif step == "assemble":
                llm = _ensure_llm(job.slug, job, make_llm, llm_cache)
                if llm is None and not job.no_llm and not warned:
                    warned = True
                    status.warnings.append(NO_LLM_WARNING)
                summary = run_assemble(job.slug, llm)
            else:
                summary = None

            if summary is not None:
                status.warnings.extend(getattr(summary, "warnings", None) or [])
            status.llm_calls = getattr(llm_cache.get("llm"), "calls", 0)
            write_status(status)

        if "assemble" in job.steps:
            save_used(job.slug)
        status.state = "done"
    except Exception as error:
        traceback.print_exc()
        status.state = "error"
        status.error = str(error) or type(error).__name__

    status.finished_at = datetime.now()
    write_status(status)
    return status
