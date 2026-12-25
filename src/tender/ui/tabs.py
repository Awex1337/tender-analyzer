"""Вкладки, которые помнят открытую, когда на экран возвращаются с другого."""

from __future__ import annotations

from collections.abc import Sequence

import streamlit as st

__all__ = ["remembered_tabs", "remember_tab"]


def remember_tab(key: str, number: int) -> None:
    """Открыть вкладку ``number``, когда экран покажут. Вызывать с другого экрана."""
    st.session_state[f"{key}-last"] = number


def remembered_tabs(labels: Sequence[str], key: str) -> list[st.delta_generator.DeltaGenerator]:
    """Вкладки экрана; после возврата открыта та же, что была.

    Начальная вкладка меняется, только когда вкладки создаются заново. Если менять
    её вслед за нажатиями, Streamlit сбрасывает выбор и нажатие теряется.
    """
    last_key, start_key = f"{key}-last", f"{key}-start"
    names = tuple(labels)
    start = st.session_state.get(start_key)
    if key not in st.session_state or start is None or start[0] != names:
        number = st.session_state.get(last_key, 0)
        start = (names, number if number < len(names) else 0)
        st.session_state[start_key] = start
    tabs = st.tabs(names, default=names[start[1]], key=key, on_change="rerun")
    st.session_state[last_key] = next((i for i, tab in enumerate(tabs) if tab.open), start[1])
    return tabs
