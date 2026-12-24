"""Экран «Обработка»: управление, состояние, шаги и журнал."""

from __future__ import annotations

import html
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
from tender.ui.state import PROCESSING, go, set_error
from tender.ui.style import page_title
from tender.workspace import require_tender

__all__ = ["elapsed", "log_tail", "render", "start_button", "step_states", "worker_warning"]

# Подписи шагов обработки.
STEPS: dict[str, str] = {
    "ingest": "Опись документов",
    "extract": "Чтение документов",
    "assemble": "Сборка перечня",
}

# Заголовок состояния: для обработки и для проверки состава.
_TITLES: dict[str, str] = {
    "queued": "Ждёт очереди",
    "running": "Идёт обработка",
    "done": "Обработка закончена",
    "error": "Ошибка",
    "stopped": "Остановлено",
}
_CHECK_TITLES: dict[str, str] = {
    **_TITLES,
    "running": "Проверяется состав",
    "done": "Состав проверен",
}

# Имя журнала задачи в рабочем каталоге тендера.
_LOG_NAME = "job.log"

# Сколько строк журнала показывать и высота его окна.
_LOG_LINES = 200
_LOG_HEIGHT = 300

_RERUN_TEXT = (
    "Все документы будут прочитаны заново, на большом тендере это долго. "
    "Ручные правки сохранятся: после обработки нажмите «Перенести правки» на экране «Перечень»."
)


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


def step_states(status: JobStatus) -> list[tuple[str, str, str]]:
    """Шаги задачи: подпись, состояние и его вид (``done``, ``now``, ``bad``, ``wait``)."""
    current = status.steps.index(status.step) if status.step in status.steps else -1
    result: list[tuple[str, str, str]] = []
    for number, step in enumerate(status.steps):
        if status.state == "done" or number < current:
            state = ("Готово", "done")
        elif number > current:
            state = ("Ещё не начат", "wait")
        elif status.state == "error":
            state = ("Ошибка", "bad")
        elif status.state == "stopped":
            state = ("Остановлен", "bad")
        else:
            state = ("Идёт", "now")
        result.append((STEPS[step], *state))
    return result


def _start(slug: str) -> None:
    """Поставить тендер в очередь; ошибку показать на следующем запуске."""
    try:
        require_tender(slug)
        submit(slug)
    except ValueError as error:
        set_error(error)
        return
    go(PROCESSING, slug)


@st.dialog("Обработать заново?")
def _confirm(slug: str) -> None:
    st.write(_RERUN_TEXT)
    with st.container(horizontal=True):
        # Экран меняется в обработчике: после него диалог закрывает полный перезапуск.
        if st.button(
            "Обработать заново", type="primary", key="rerun-confirm", on_click=_start, args=(slug,)
        ) or st.button("Отмена", key="rerun-cancel"):
            st.rerun()


def start_button(slug: str, *, active: bool, changed: bool = False, disabled: bool = False) -> None:
    """Главная кнопка: первая обработка, повторная или применение изменений.

    Args:
        slug: Слаг тендера.
        active: Задача уже идёт или ждёт очереди.
        changed: Документы изменились после сборки: пользователь применяет изменения
            сам, поэтому подтверждение не нужно.
        disabled: Обрабатывать нечего.
    """
    blocked = active or disabled
    if changed or not (work_dir(slug) / "result.json").is_file():
        st.button(
            "Применить и обработать заново" if changed else "Обработать",
            key="job-start",
            type="primary",
            disabled=blocked,
            on_click=_start,
            args=(slug,),
        )
    elif st.button("Обработать заново", key="job-rerun", type="primary", disabled=blocked):
        _confirm(slug)


def worker_warning() -> None:
    """Предупредить, что задачи некому выполнять."""
    if not worker_alive():
        st.warning("Обработчик не запущен. Закройте программу и запустите её снова")


def _between(left: str, right: str, *, title: bool = False) -> None:
    """Строка с текстом слева и сведениями справа."""
    with st.container(horizontal=True, horizontal_alignment="distribute", vertical_alignment="center"):
        if title:
            st.subheader(left, width="content")
        else:
            st.markdown(left, width="content")
        st.caption(right, width="content")


def _state(status: JobStatus) -> None:
    """Карточка состояния и шаги задачи."""
    titles = _CHECK_TITLES if status.check_only else _TITLES
    with st.container(border=True, key="table-state"):
        _between(titles[status.state], f"Прошло {elapsed(status)}", title=True)
        if status.doc_total:
            st.progress(
                status.doc_no / status.doc_total,
                text=f"Документ {status.doc_no} из {status.doc_total}: {status.doc}",
            )
        st.caption(f"Обращений к модели: {status.llm_calls}")

    if status.error:
        st.error(status.error)
    if status.state in ("stopped", "error") and not status.check_only:
        st.warning("Обработка не закончена, перечень может не соответствовать документам")

    with st.container(border=True, key="table-steps"):
        st.html(
            "".join(
                f'<div class="ta-step {kind if kind == "now" else ""}">'
                f'<span>{html.escape(name)}</span><span class="{kind}">{text}</span></div>'
                for name, text, kind in step_states(status)
            )
        )
    if status.warnings:
        with st.expander(f"Предупреждения: {len(status.warnings)}"):
            for text in status.warnings:
                st.text(text)


def _toggle_log() -> None:
    st.session_state["show-log"] = not st.session_state.get("show-log", False)


@st.fragment(run_every=3)
def _panel(slug: str, seen: tuple[str, str] | None) -> None:
    """Состояние и журнал; при смене состояния задачи обновляется весь экран."""
    status = latest_status(slug)
    if status is not None and (status.id, status.state) != seen:
        st.rerun()

    worker_warning()
    if status is None:
        st.info("Тендер ещё не обрабатывался.")
        return
    _state(status)

    opened = st.session_state.get("show-log", False)
    with st.container(
        horizontal=True, horizontal_alignment="distribute", vertical_alignment="center"
    ):
        st.subheader("Журнал", width="content")
        st.button(
            "Скрыть журнал" if opened else "Показать журнал",
            key="log-toggle",
            on_click=_toggle_log,
        )
    if opened:
        st.code(log_tail(slug) or "Журнал пуст.", language=None, height=_LOG_HEIGHT)


def render(slug: str | None) -> None:
    """Экран «Обработка» выбранного тендера."""
    if slug is None:
        st.header("Обработка")
        st.info("Сначала добавьте тендер.")
        return

    status = latest_status(slug)
    active = status is not None and status.active
    with page_title("Обработка", "progress"):
        st.button(
            "Остановить",
            key="job-stop",
            disabled=not active,
            on_click=request_stop,
            args=(status.id if status is not None else "",),
        )
        start_button(slug, active=active)
    _panel(slug, (status.id, status.state) if status is not None else None)
