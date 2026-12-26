"""Выбор строк в таблицах: галочки, открытая строка и возврат к ним после ухода с экрана.

Галочки отмечают строки для действий над таблицей. Нажатие на ячейку делает строку
открытой: она закрашена, и о ней показывают окно (``ui/window.py``). Одно другому не мешает.
"""

from __future__ import annotations

import time
from collections.abc import Hashable, Sequence

import streamlit as st

from tender.ui.state import just_entered

__all__ = ["chosen_numbers", "current_row", "forget_rows", "ignore_clicks", "set_current", "start_selection", "take_click"]


# Сколько секунд после закрытия окна выбор ячейки не считается нажатием.
_IGNORE_SECONDS = 0.4


def current_row(name: str) -> Hashable | None:
    """Открытая строка экрана ``name``."""
    return st.session_state.get(f"{name}-current")


def set_current(name: str, ident: Hashable | None) -> None:
    """Сделать строку открытой."""
    st.session_state[f"{name}-current"] = ident


def forget_rows(name: str) -> None:
    """Забыть галочки и открытую строку экрана."""
    for key in ("current", "boxes"):
        st.session_state.pop(f"{name}-{key}", None)


def start_selection(name: str, key: str, idents: Sequence[Hashable]) -> dict:
    """С чем таблица открывается: после возврата на экран стоят прежние галочки.

    Args:
        name: Имя экрана, под которым выбор запомнен.
        key: Ключ таблицы.
        idents: Строки таблицы по порядку; каждая узнаётся по своему значению.
    """
    if just_entered() and key not in st.session_state:
        st.session_state["table-start"] = (key, st.session_state.get(f"{name}-boxes", ()))
    table, wanted = st.session_state.get("table-start", (None, ()))
    rows = [i for i, ident in enumerate(idents) if ident in wanted] if table == key else []
    return {"rows": rows, "columns": [], "cells": []}


def ignore_clicks() -> None:
    """Окно строки только что закрыли: таблица получает фокус и может сама выбрать ячейку."""
    st.session_state["table-ignore"] = time.monotonic() + _IGNORE_SECONDS


def take_click(name: str, key: str, idents: Sequence[Hashable], start: dict) -> bool:
    """Обработать нажатие на ячейку таблицы ``key``; вызывать до самой таблицы.

    Строка становится открытой, а выбор ячейки снимается: иначе повторное нажатие
    на ту же ячейку ничего бы не изменило. ``start`` — выбор, с которым открыли таблицу.
    ``True``, если нажали.
    """
    state = st.session_state.get(key)
    if state is None:
        # Таблица новая: дальше галочки сравниваются с теми, с которыми она открылась.
        st.session_state["table-boxes"] = (key, start["rows"])
        return False
    selection = state["selection"]
    rows, cells = list(selection.get("rows", [])), list(selection.get("cells", []))
    seen, before = st.session_state.get("table-boxes", (None, []))
    st.session_state["table-boxes"] = (key, rows)
    if not cells:
        return False
    st.session_state[key] = {"selection": {"rows": rows, "columns": [], "cells": []}}
    if time.monotonic() < st.session_state.pop("table-ignore", 0):
        return False
    # Когда снимают галочку, Streamlit может сам выбрать ячейку: это не нажатие.
    if (seen == key and rows != before) or cells[0][0] >= len(idents):
        return False
    set_current(name, idents[cells[0][0]])
    return True


def chosen_numbers(name: str, selection: dict, idents: Sequence[Hashable]) -> list[int]:
    """Номера строк, с которыми работают действия: отмеченные, а без галочек открытая."""
    rows = sorted(number for number in selection.get("rows", []) if number < len(idents))
    st.session_state[f"{name}-boxes"] = tuple(idents[number] for number in rows)
    if rows:
        return rows
    current = current_row(name)
    return [idents.index(current)] if current is not None and current in idents else []
