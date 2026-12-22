"""Единственный скрипт Streamlit: выбор тендера и его экрана."""

from __future__ import annotations

from collections.abc import Callable

import streamlit as st

from tender.ui import extra, inventory, positions, progress, quality, tenders, upload
from tender.ui.state import show_error
from tender.workspace import list_tenders

# Экраны приложения: имя экрана — функция отрисовки по слага тендера.
SCREENS: dict[str, Callable[[str | None], None]] = {
    "Тендеры": tenders.render,
    "Новый тендер": upload.render,
    "Ход обработки": progress.render,
    "Опись": inventory.render,
    "Перечень": positions.render,
    "Отброшено и узлы": extra.render,
    "Качество": quality.render,
}


def main() -> None:
    """Собрать боковую панель и показать выбранный экран."""
    st.set_page_config(page_title="Анализ тендеров", layout="wide")

    titles = {info.slug: info.title for info in list_tenders()}
    if st.session_state.get("slug") not in titles:
        st.session_state.pop("slug", None)
        if titles:
            st.session_state["slug"] = next(iter(titles))

    slug = st.sidebar.selectbox(
        "Тендер",
        list(titles),
        key="slug",
        format_func=lambda s: titles.get(s, s),
    )
    if st.session_state.get("screen") not in SCREENS:
        st.session_state.pop("screen", None)

    screen = st.sidebar.radio("Экран", list(SCREENS), key="screen")

    show_error()
    if screen in SCREENS:
        SCREENS[screen](slug)


main()
