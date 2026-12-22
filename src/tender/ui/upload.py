"""Экран создания нового тендера: название, файлы и книга результата."""

from __future__ import annotations

from typing import Any

import streamlit as st

from tender.jobs.queue import submit
from tender.ui.state import go, set_error
from tender.workspace import create_tender


def _create() -> None:
    """Создать тендер из введённых значений и поставить задачу в очередь."""
    title = st.session_state.get("new-title") or ""
    files: list[tuple[str, Any]] = [
        (file.name, file) for file in (st.session_state.get("new-files") or [])
    ]
    book_value = st.session_state.get("new-book")
    book: tuple[str, Any] | None = (
        (book_value.name, book_value) if book_value is not None else None
    )

    try:
        slug = create_tender(title, files, book)
        submit(slug)
    except (ValueError, OSError) as error:
        set_error(error)
        return

    go("Ход обработки", slug)


def render(slug: str | None = None) -> None:
    """Показать форму создания нового тендера."""
    st.header("Новый тендер")
    st.text_input("Название", key="new-title")
    st.file_uploader("Файлы тендера", accept_multiple_files=True, key="new-files")
    st.file_uploader(
        "Книга «Расчет» (необязательно, для проверки качества)",
        type=["xlsx", "xlsm"],
        key="new-book",
    )
    st.button("Обработать", key="new-submit", type="primary", on_click=_create)
