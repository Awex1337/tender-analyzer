"""Окно строки поверх таблицы: откуда она взята, действия с ней и переход к соседним."""

from __future__ import annotations

from collections.abc import Callable, Hashable, Sequence

import streamlit as st

from tender.ui.selection import current_row, ignore_clicks, set_current
from tender.ui.state import current_screen, show_error

__all__ = ["open_window", "row_window"]

_TITLE = "Откуда взята"


def _key(name: str) -> str:
    return f"{name}-window"


def open_window(name: str, ident: Hashable) -> None:
    """Показать окно строки ``ident`` экрана ``name``."""
    set_current(name, ident)
    st.session_state[_key(name)] = 0


def _close(name: str) -> None:
    st.session_state.pop(_key(name), None)


def _dismiss(name: str) -> None:
    """Окно закрыл человек."""
    _close(name)
    ignore_clicks()


def _stamp() -> tuple[object, ...]:
    """Меняется, когда нужно обновить весь экран: записали правку или ушли к документу."""
    return st.session_state.get("table-no", 0), current_screen()


def row_window(
    name: str, idents: Sequence[Hashable], body: Callable[[int], None], *, moved: str = ""
) -> None:
    """Окно открытой строки, если его открыли. Вызывать в конце экрана.

    Args:
        name: Имя экрана.
        idents: Строки, по которым можно листать, в порядке таблицы.
        body: Рисует содержимое по номеру строки.
        moved: Что сказать, если строка ушла из таблицы и показана соседняя.
    """
    if _key(name) not in st.session_state:
        return
    if not idents:
        _close(name)
        return
    if current_row(name) not in idents:
        # Строку удалили, или после правки она не подходит под отбор: показать ту, что встала на её место.
        set_current(name, idents[min(st.session_state[_key(name)], len(idents) - 1)])
        if moved:
            st.toast(moved)
    stamp = _stamp()

    @st.dialog(_TITLE, width="large", on_dismiss=lambda: _dismiss(name))
    def window() -> None:
        if _stamp() != stamp:
            st.rerun()
        number = idents.index(current_row(name))
        st.session_state[_key(name)] = number
        show_error()
        with st.container(horizontal=True, vertical_alignment="center", key="window-steps"):
            st.button(
                "Предыдущая",
                key="window-previous",
                icon=":material/arrow_back:",
                disabled=number == 0,
                on_click=set_current,
                args=(name, idents[number - 1]),
            )
            st.button(
                "Следующая",
                key="window-next",
                icon=":material/arrow_forward:",
                disabled=number + 1 == len(idents),
                on_click=set_current,
                args=(name, idents[(number + 1) % len(idents)]),
            )
            st.markdown(f"Строка {number + 1} из {len(idents)}", width="content")
        body(number)

    window()
