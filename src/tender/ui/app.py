"""Единственный скрипт Streamlit: выбор тендера и его экрана."""

from __future__ import annotations

from collections.abc import Callable
from hashlib import sha256

import streamlit as st

from tender.ui import documents, full, positions, progress, quality, tenders
from tender.ui.local_folder import local_mode
from tender.ui.scroll import keep_scroll, start_run
from tender.ui.state import (
    DOCUMENTS,
    FULL,
    POSITIONS,
    PROCESSING,
    QUALITY,
    TENDERS,
    close_draft,
    go,
    is_draft,
    mark_shown,
    show_error,
)
from tender.ui.style import apply_style
from tender.workspace import list_tenders

# Экраны приложения по ходу работы: имя экрана — функция отрисовки по слагу тендера.
SCREENS: dict[str, Callable[[str | None], None]] = {
    TENDERS: tenders.render,
    DOCUMENTS: documents.render,
    PROCESSING: progress.render,
    POSITIONS: positions.render,
    FULL: full.render,
    QUALITY: quality.render,
}


def _menu(current: str) -> None:
    """Крупные пункты меню: нажимается вся строка, текущий экран выделен."""
    with st.container(key="menu"):
        for screen in SCREENS:
            st.button(
                screen,
                key=f"screen-{screen}",
                type="secondary" if screen == current else "tertiary",
                width="stretch",
                on_click=go,
                args=(screen,),
            )


def _view_key(slug: str) -> str:
    """Для обновления вкладки. Не передаём в адресе название или путь."""
    return sha256(slug.encode()).hexdigest()[:24]


def main() -> None:
    """Собрать боковую панель и показать выбранный экран."""
    st.set_page_config(page_title="Анализ тендеров", layout="wide", initial_sidebar_state=260)
    apply_style()

    titles = {info.slug: info.title for info in list_tenders()}
    if local_mode() and "shown" not in st.session_state and "view" in st.query_params:
        # Из адреса нельзя задать произвольный путь или команду.
        for saved in titles:
            if _view_key(saved) == st.query_params["view"]:
                go(DOCUMENTS, saved)
                break
    if st.session_state.get("slug") not in titles:
        st.session_state.pop("slug", None)
        if titles:
            st.session_state["slug"] = next(iter(titles))

    screen = st.session_state.get("screen")
    if screen not in SCREENS:
        screen = TENDERS

    with st.sidebar:
        st.markdown("#### Анализ тендеров")
        slug = st.selectbox(
            "Открытый тендер",
            list(titles),
            key="slug",
            format_func=lambda s: titles.get(s, s),
            placeholder="Тендеров пока нет",
            on_change=close_draft,
        )
        _menu(screen)

    if local_mode():
        if slug and screen == DOCUMENTS and not is_draft():
            if st.query_params.get("view") != _view_key(slug):
                st.query_params["view"] = _view_key(slug)
        elif "view" in st.query_params:
            del st.query_params["view"]
    show_error()
    start_run()
    SCREENS[screen](slug)
    keep_scroll(f"{screen}|{'' if is_draft() else slug}")
    mark_shown()


main()
