"""Просмотр источника позиции: место в документе и исходный текст."""

from __future__ import annotations

import hashlib
import html
from pathlib import Path

import pandas as pd
import streamlit as st

from tender.config import work_dir
from tender.preview import document_path, docx_table, pdf_page, xlsx_rows
from tender.review import name_with_mark, source_place
from tender.schema import Position, SourceRef
from tender.ui.places import Place, open_place
from tender.ui.style import muted
from tender.ui.tabs import remembered_tabs

__all__ = ["render_source", "show_fragment"]

# Цвет подсветки нужной строки таблицы и цвет текста на ней.
HIGHLIGHT_COLOR = "#fff3bf"
TEXT_COLOR = "#212529"


@st.cache_data(max_entries=50, show_spinner="Открываю страницу…")
def _page(path: str, mtime: float, page: int) -> bytes:
    """PNG-байты страницы ``page`` из PDF-файла ``path``.

    ``mtime`` входит в ключ кэша: при изменении файла страница рендерится заново.
    """
    return pdf_page(Path(path), page)


def _show_table(preview: object) -> None:
    """Таблица-фрагмент с подсветкой нужной строки."""
    header: list[str] = preview.header
    rows: list[list[str]] = preview.rows
    numbers: list[int] = preview.numbers
    highlight: int = preview.highlight

    columns: list[str] = ["Строка"] + [f"{i}. {title}" for i, title in enumerate(header, 1)]
    data: list[list[object]] = [[num] + row for num, row in zip(numbers, rows)]
    frame = pd.DataFrame(data, columns=columns)

    def paint(series: pd.Series) -> list[str]:
        if series.iloc[0] == highlight:
            return [f"background-color: {HIGHLIGHT_COLOR}; color: {TEXT_COLOR}"] * len(series)
        return [""] * len(series)

    st.dataframe(frame.style.apply(paint, axis=1), hide_index=True)


def show_fragment(path: Path, source: SourceRef) -> bool:
    """Строки таблицы Word или Excel вокруг нужной; ``False``, если показать нечего."""
    suffix = path.suffix.lower()
    preview = None
    if suffix == ".docx" and source.table is not None and source.row is not None:
        preview = docx_table(path, source.table, source.row)
    elif suffix in (".xlsx", ".xlsm") and source.sheet is not None and source.row is not None:
        preview = xlsx_rows(path, source.sheet, source.row)
    if preview is None:
        return False
    _show_table(preview)
    return True


def _show_source(slug: str, source: SourceRef, scanned: bool, title: str, key: str) -> None:
    """Место в документе, исходный текст и сам лист для одного источника."""
    wd = work_dir(slug)
    st.html(f'<div class="ta-file">{html.escape(source_place(source))}</div>')
    st.button(
        "Открыть в документах",
        key=key,
        icon=":material/open_in_new:",
        on_click=open_place,
        args=(slug, Place(source, title)),
    )
    if source.snippet:
        st.html(f'<div class="ta-snippet">{html.escape(source.snippet)}</div>')
    if scanned:
        muted("Страница отсканирована. Сверьте количество с документом.")
    path = document_path(wd, source.file)
    if path is None:
        st.warning("Файл не найден, показан только исходный текст")
    else:
        try:
            if path.suffix.lower() == ".pdf" and source.page is not None:
                st.image(_page(str(path), path.stat().st_mtime, source.page))
            else:
                show_fragment(path, source)
        except Exception as error:
            st.warning(f"Не удалось открыть документ: {error}")


def _tab_label(number: int, source: SourceRef) -> str:
    """Подпись источника: в одном файле позиция бывает на нескольких листах."""
    page = f", с. {source.page}" if source.page is not None else ""
    return f"{number}. {Path(source.file).name}{page}"


def render_source(slug: str, position: Position) -> None:
    """Показать место в документе, откуда взята позиция ``position``.

    Args:
        slug: Имя тендера; определяет рабочий каталог с файлами.
        position: Позиция перечня, источники которой нужно показать.
    """
    if not position.sources:
        st.info("Источника нет: строка добавлена вручную.")
        return
    scanned = "ocr" in position.flags
    title = name_with_mark(position)
    if len(position.sources) == 1:
        _show_source(slug, position.sources[0], scanned, title, "source-open-1")
    else:
        labels = [_tab_label(i, src) for i, src in enumerate(position.sources, 1)]
        ident = hashlib.sha256(repr((slug, title, labels)).encode()).hexdigest()[:12]
        tabs = remembered_tabs(labels, f"source-tabs-{ident}")
        for number, (tab, src) in enumerate(zip(tabs, position.sources), 1):
            with tab:
                _show_source(slug, src, scanned, title, f"source-open-{number}")
