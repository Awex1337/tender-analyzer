"""Просмотр источника позиции: место в документе и исходный текст."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import streamlit as st

from tender.config import work_dir
from tender.preview import document_path, docx_table, pdf_page, xlsx_rows
from tender.review import source_place
from tender.schema import Position

__all__ = ["render_source"]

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


def _show_source(wd: Path, source: object) -> None:
    """Место в документе и исходный текст для одного источника."""
    st.caption(source_place(source))
    path = document_path(wd, source.file)
    if path is None:
        st.warning("Файл не найден, показан только исходный текст")
    else:
        suffix = path.suffix.lower()
        try:
            if suffix == ".pdf" and source.page is not None:
                st.image(_page(str(path), path.stat().st_mtime, source.page))
            elif suffix == ".docx" and source.table is not None and source.row is not None:
                preview = docx_table(path, source.table, source.row)
                if preview is not None:
                    _show_table(preview)
            elif suffix in (".xlsx", ".xlsm") and source.sheet is not None and source.row is not None:
                preview = xlsx_rows(path, source.sheet, source.row)
                if preview is not None:
                    _show_table(preview)
        except Exception as error:
            st.warning(f"Не удалось открыть документ: {error}")
    st.text("Исходный текст")
    st.code(source.snippet or "—", language=None, wrap_lines=True)


def render_source(slug: str, position: Position) -> None:
    """Показать место в документе, откуда взята позиция ``position``.

    Args:
        slug: Имя тендера; определяет рабочий каталог с файлами.
        position: Позиция перечня, источники которой нужно показать.
    """
    st.subheader("Откуда взято")
    if not position.sources:
        st.info("Источника нет: строка добавлена вручную.")
        return
    wd = work_dir(slug)
    if len(position.sources) == 1:
        _show_source(wd, position.sources[0])
    else:
        tabs = st.tabs(
            [f"{i}. {Path(src.file).name}" for i, src in enumerate(position.sources, 1)]
        )
        for tab, src in zip(tabs, position.sources):
            with tab:
                _show_source(wd, src)
