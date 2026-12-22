"""Экран «Тендеры»: список тендеров и их состояние."""

from __future__ import annotations

import streamlit as st

from tender.bench import read_bench_rows
from tender.jobs.queue import State
from tender.ui.state import go
from tender.workspace import TenderInfo, list_tenders

# Подписи состояний задачи на экране списка.
STATES: dict[str, str] = {
    "queued": "в очереди",
    "running": "в работе",
    "done": "готов",
    "error": "ошибка",
    "stopped": "остановлен",
}

# Экран, на который ведёт кнопка «Открыть» в зависимости от результата.
_RESULT_SCREEN = "Перечень"
_WORK_SCREEN = "Ход обработки"


def tender_state(info: TenderInfo) -> str:
    """Подпись состояния тендера: состояние задачи либо признак результата."""
    if info.status is not None:
        return STATES[info.status.state]
    return "готов" if info.has_result else "не обработан"


def last_recalls() -> dict[str, float]:
    """Последняя известная полнота каждого тендера из журнала эталона."""
    recalls: dict[str, float] = {}
    for row in read_bench_rows():
        if row.recall is not None:
            recalls[row.tender] = float(row.recall)
    return recalls


def render(slug: str | None) -> None:
    """Список тендеров: название, дата, состояние и полнота."""
    st.header("Тендеры")
    st.button("Новый тендер", key="new-tender", on_click=go, args=("Новый тендер",))

    infos = list_tenders()
    if not infos:
        st.info("Тендеров пока нет.")
        return

    recalls = last_recalls()
    for info in infos:
        columns = st.columns([4, 2, 2, 2, 1])
        columns[0].write(info.title)
        columns[1].write(f"{info.created_at:%d.%m.%Y %H:%M}")
        columns[2].write(tender_state(info))
        recall = recalls.get(info.slug)
        columns[3].write(f"полнота {recall * 100:.1f} %" if recall is not None else "—")
        screen = _RESULT_SCREEN if info.has_result else _WORK_SCREEN
        columns[4].button(
            "Открыть",
            key=f"open-{info.slug}",
            on_click=go,
            args=(screen, info.slug),
        )
