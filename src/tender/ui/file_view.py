"""Просмотр и скачивание файла тендера в браузере.

Программу могут открыть по ссылке с другого компьютера, поэтому файл
показывается и отдаётся через страницу, а не открывается на этом компьютере.
"""

from __future__ import annotations

import html
from pathlib import Path

import streamlit as st

from tender.config import work_dir
from tender.preview import document_path, pdf_page_count, pdf_sheet
from tender.review import source_place
from tender.ui.places import Place
from tender.ui.source_view import show_fragment
from tender.ui.style import muted

__all__ = ["download_file", "file_button", "view_place"]

# Ширина картинки страницы: на листе А1 ещё читается основная надпись.
_SHEET_WIDTH = 2400

_PAGE_KEY = "file-page"


@st.cache_data(max_entries=30, show_spinner="Открываю страницу…")
def _sheet(path: str, mtime: float, page: int) -> bytes:
    """Картинка страницы; ``mtime`` в ключе кэша, чтобы заметить замену файла."""
    return pdf_sheet(Path(path), page, _SHEET_WIDTH)


def download_file(path: Path, key: str, *, label: str = "Скачать", link: bool = False) -> None:
    """Кнопка скачивания; файл читается с диска только после нажатия."""
    st.download_button(
        label,
        path.read_bytes,
        file_name=path.name,
        mime="application/octet-stream",
        key=key,
        type="tertiary" if link else "secondary",
        on_click="ignore",
    )


def _turn(step: int, total: int) -> None:
    """Перелистнуть; при быстрых нажатиях за край документа не выйти."""
    st.session_state[_PAGE_KEY] = min(max(st.session_state[_PAGE_KEY] + step, 1), total)


def _pages(path: Path) -> None:
    """Страницы PDF по одной и кнопка скачивания."""
    try:
        total = pdf_page_count(path)
    except Exception as error:
        st.warning(f"Не удалось показать файл, скачайте его: {error}")
        download_file(path, "file-download")
        return
    # Файл могли заменить более коротким: такой страницы в нём уже нет.
    page = min(st.session_state.get(_PAGE_KEY, 1), total)
    st.session_state[_PAGE_KEY] = page
    with st.container(horizontal=True, vertical_alignment="bottom"):
        st.button("Назад", key="file-prev", disabled=page <= 1, on_click=_turn, args=(-1, total))
        st.number_input(
            f"Страница из {total}", min_value=1, max_value=total, key=_PAGE_KEY, width=160
        )
        st.button("Вперёд", key="file-next", disabled=page >= total, on_click=_turn, args=(1, total))
        download_file(path, "file-download")
    try:
        st.image(_sheet(str(path), path.stat().st_mtime, page), width=_SHEET_WIDTH)
    except Exception as error:
        st.warning(f"Не удалось показать страницу, скачайте файл: {error}")


@st.dialog("Просмотр файла", width="large")
def _view(path: Path) -> None:
    """Просмотр PDF с первой страницы."""
    st.html(f'<div class="ta-file">{html.escape(path.name)}</div>')
    _pages(path)


@st.dialog("Место в документе", width="large")
def _view_place(path: Path, place: Place) -> None:
    """Что искать и сам документ: PDF на нужной странице, у Word и Excel строки таблицы."""
    source = place.source
    st.html(
        f'<div class="ta-name">{html.escape(place.title)}</div>'
        f'<div class="ta-muted ta-file">{html.escape(source_place(source))}</div>'
    )
    if source.snippet and source.snippet != place.title:
        st.html(f'<div class="ta-snippet">{html.escape(source.snippet)}</div>')
    if path.suffix.lower() == ".pdf":
        _pages(path)
        return
    try:
        shown = show_fragment(path, source)
    except Exception as error:
        st.warning(f"Не удалось показать место, скачайте файл: {error}")
    else:
        if not shown:
            muted("Здесь виден только текст строки. Чтобы посмотреть вокруг, скачайте файл.")
    download_file(path, "file-download")


def view_place(slug: str, place: Place) -> None:
    """Открыть окно с местом строки в документе."""
    path = document_path(work_dir(slug), place.source.file)
    if path is None:
        return
    st.session_state[_PAGE_KEY] = max(place.source.page or 1, 1)
    _view_place(path, place)


def file_button(slug: str, file: str, ident: str) -> None:
    """Кнопка файла: PDF открывается в окне просмотра, остальное скачивается.

    Args:
        slug: Имя тендера.
        file: Путь файла в описи.
        ident: Часть ключа кнопки, своя у каждого файла.
    """
    path = document_path(work_dir(slug), file)
    key = f"link-file-{ident}"
    if path is None:
        st.button("Нет файла", key=key, type="tertiary", disabled=True)
    elif path.suffix.lower() != ".pdf":
        download_file(path, key, link=True)
    elif st.button("Открыть", key=key, type="tertiary"):
        st.session_state.pop(_PAGE_KEY, None)
        _view(path)
