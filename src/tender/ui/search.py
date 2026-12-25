"""Поиск и отбор по файлу, общие для экранов с таблицами."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import PurePosixPath

import streamlit as st

__all__ = ["file_box", "search_box"]


def search_box(label: str, key: str, on_change: Callable[[], None] | None = None) -> str:
    """Поле поиска; запрос сохраняется при переходе на другой экран и обратно."""
    return st.text_input(
        label,
        key=key,
        placeholder=label,
        label_visibility="collapsed",
        icon=":material/search:",
        on_change=on_change or "rerun",
        persist_state="session",
    )


def file_box(
    files: Iterable[str], key: str, on_change: Callable[[], None] | None = None
) -> str | None:
    """Отбор по файлу; одинаковые имена из разных папок показаны с папкой."""
    paths = sorted(set(files), key=lambda path: (PurePosixPath(path).name.lower(), path))
    names = [PurePosixPath(path).name for path in paths]

    def label(path: str) -> str:
        if not path:
            return "Все файлы"
        name = PurePosixPath(path).name
        return path if names.count(name) > 1 else name

    chosen = st.selectbox(
        "Файл",
        ["", *paths],
        key=key,
        format_func=label,
        label_visibility="collapsed",
        on_change=on_change or "rerun",
        persist_state="session",
    )
    return chosen or None
