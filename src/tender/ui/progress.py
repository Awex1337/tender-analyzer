"""Экран «Ход обработки»: состояние задачи, прогресс по документам и журнал."""

from __future__ import annotations

from datetime import datetime

import streamlit as st

from tender.config import work_dir
from tender.jobs.queue import (
    JobStatus,
    latest_status,
    request_stop,
    submit,
    worker_alive,
)
from tender.ui.state import set_error
from tender.ui.tenders import STATES

# Подписи шагов обработки.
STEPS: dict[str, str] = {
    "ingest": "опись",
    "extract": "извлечение",
    "assemble": "сборка",
}

# Имя журнала задачи в рабочем каталоге тендера.
_LOG_NAME = "job.log"

# Сколько строк журнала показывать.
_LOG_LINES = 30


def log_tail(slug: str, count: int = _LOG_LINES) -> str:
    """Последние строки журнала задачи; без файла — пустая строка."""
    path = work_dir(slug) / "logs" / _LOG_NAME
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    lines = text.splitlines()
    return "\n".join(lines[-count:]) if lines else ""


def elapsed(status: JobStatus, now: datetime | None = None) -> str:
    """Продолжительность обработки: от начала до конца либо до текущего момента."""
    if status.started_at is None:
        return "—"
    end = status.finished_at or now or datetime.now()
    seconds = max(0, int((end - status.started_at).total_seconds()))
    return f"{seconds // 60} мин {seconds % 60:02d} с"


def _start(slug: str) -> None:
    """Поставить тендер в очередь; ошибку показать на следующем запуске."""
    try:
        submit(slug)
    except ValueError as error:
        set_error(error)


@st.fragment(run_every=3)
def _panel(slug: str) -> None:
    """Состояние задачи тендера: прогресс, журнал и кнопки управления."""
    status = latest_status(slug)
    active = status is not None and status.state in ("queued", "running")

    if active:
        st.session_state["progress-active"] = status.id
    elif status is not None and st.session_state.get("progress-active") == status.id:
        # Задача закончилась: метка больше не нужна, другие экраны перечитают состояние.
        st.session_state.pop("progress-active", None)
        st.rerun()

    if not worker_alive():
        st.warning("Обработчик не запущен. Закройте программу и запустите её снова")

    if status is None:
        st.info("Тендер ещё не обрабатывался.")
    else:
        st.subheader(STATES[status.state])
        step = STEPS.get(status.step or "", status.step or "—")
        st.write(
            f"шаг: {step}, время: {elapsed(status)}, "
            f"вызовов модели: {status.llm_calls}"
        )
        if status.doc_total:
            st.progress(
                status.doc_no / status.doc_total,
                text=f"Документ {status.doc_no} из {status.doc_total}: {status.doc}",
            )
        if status.error:
            st.error(status.error)
        if status.state in ("stopped", "error"):
            st.warning("Обработка не закончена, перечень может не соответствовать документам")
        for text in status.warnings:
            st.caption(f"Предупреждение: {text}")
        st.code(log_tail(slug) or "Журнал пуст.", language=None)

    if active and status is not None:
        st.button(
            "Остановить",
            key="job-stop",
            on_click=request_stop,
            args=(status.id,),
        )
    else:
        st.button(
            "Обработать заново" if status is not None else "Обработать",
            key="job-start",
            on_click=_start,
            args=(slug,),
        )


def render(slug: str | None) -> None:
    """Экран «Ход обработки» выбранного тендера."""
    st.header("Ход обработки")
    if slug is None:
        st.info("Сначала добавьте тендер.")
        return
    _panel(slug)
