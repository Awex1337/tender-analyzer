"""Все ручные правки сразу: сколько их, перенести, отменить и вернуть отменённые."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import streamlit as st

from tender.config import work_dir
from tender.edits import load_reset, reset_edits, restore_reset, transfer_saved
from tender.storage_lock import storage_lock
from tender.ui.edit_store import bump, update_journal
from tender.ui.state import set_error

__all__ = ["render_reset"]

_KEPT_TEXT = "Правки не сотрутся: их вернёт кнопка «Вернуть отменённые правки» на этом экране."
_REPLACED_TEXT = "Правки, отменённые в прошлый раз ({count}), после этого вернуть кнопкой будет нельзя."


def _done(slug: str) -> None:
    update_journal(slug)
    bump()


def _transfer(slug: str) -> None:
    """Перенести сохранённые правки на заново собранный перечень."""
    try:
        with storage_lock():
            transfer_saved(work_dir(slug))
    except (ValueError, OSError) as error:
        set_error(error)
        return
    _done(slug)


def _confirm(slug: str, text: str, label: str, action: Callable[[Path], int]) -> None:
    """Содержимое окна: что будет, замечание о прежних отменённых правках и две кнопки."""
    st.write(text)
    if action is reset_edits:
        st.write(_KEPT_TEXT)
        old = load_reset(work_dir(slug))
        if old is not None:
            st.warning(_REPLACED_TEXT.format(count=old.count))
    with st.container(horizontal=True):
        if st.button(label, key="reset-yes", type="primary"):
            try:
                with storage_lock():
                    action(work_dir(slug))
            except (ValueError, OSError) as error:
                st.error(str(error))
                return
            _done(slug)
            st.rerun()
        if st.button("Не менять", key="reset-no"):
            st.rerun()


@st.dialog("Начать без правок?")
def _fresh_dialog(slug: str, count: int) -> None:
    _confirm(
        slug,
        f"Правок к прежней сборке: {count}. Перечень останется таким, каким его собрала программа.",
        "Начать без правок",
        reset_edits,
    )


@st.dialog("Отменить все правки?")
def _reset_dialog(slug: str, count: int) -> None:
    _confirm(
        slug,
        f"Правок: {count}. Отменится всё сразу: изменённые, удалённые, добавленные, возвращённые "
        "и проверенные строки. Перечень станет таким, каким его собрала программа.",
        "Отменить все правки",
        reset_edits,
    )


@st.dialog("Вернуть отменённые правки?")
def _restore_dialog(slug: str, count: int, current: int) -> None:
    text = f"Вернутся правки, отменённые раньше: {count}."
    if current:
        text += f" Нынешние правки ({current}) уйдут на их место, их тоже можно будет вернуть этой кнопкой."
    _confirm(slug, text, "Вернуть", restore_reset)


def render_reset(slug: str, count: int, *, stale: bool) -> None:
    """Строка о ручных правках над таблицей.

    Args:
        slug: Имя тендера.
        count: Сколько правок сохранено.
        stale: Они относятся к прежней сборке.
    """
    try:
        old = load_reset(work_dir(slug))
    except (ValueError, OSError) as error:
        st.warning(f"Отменённые правки не читаются: {error}")
        old = None
    if not (stale or count or old):
        return
    with st.container(horizontal=True, vertical_alignment="center", key="edits-all"):
        if stale:
            text = f"Перечень собран заново, а правок к прежней сборке {count}." if count else "Перечень собран заново."
            st.markdown(f":material/warning: :orange[{text}]", width="content")
            st.button("Перенести правки", key="transfer-edits", type="primary", on_click=_transfer, args=(slug,))
            if count and st.button("Начать без правок", key="edits-fresh"):
                _fresh_dialog(slug, count)
        elif count:
            st.markdown(f"Ручных правок: {count}.", width="content")
        if count and not stale and st.button("Отменить все правки", key="link-edits-reset", type="tertiary"):
            _reset_dialog(slug, count)
        if old is not None and st.button(
            f"Вернуть отменённые правки: {old.count}", key="link-edits-restore", type="tertiary"
        ):
            _restore_dialog(slug, old.count, count)
