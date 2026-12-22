"""Состояние Streamlit-приложения: экран, тендер и ошибки."""

from __future__ import annotations

import streamlit as st


def go(screen: str, slug: str | None = None) -> None:
    """Переключить экран и, при необходимости, тендер.

    Вызывать только из ``on_click``: Streamlit запрещает менять значение
    виджета после того, как виджет создан.
    """
    st.session_state["screen"] = screen
    if slug is not None:
        st.session_state["slug"] = slug


def set_error(error: object) -> None:
    """Запомнить текст ошибки, чтобы показать его при следующем запуске."""
    st.session_state["error"] = str(error)


def show_error() -> None:
    """Показать сохранённую ошибку один раз и забыть её."""
    error = st.session_state.pop("error", None)
    if error is not None:
        st.error(error)
