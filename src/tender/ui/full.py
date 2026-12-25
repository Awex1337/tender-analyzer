"""Экран «Полный перечень»: все прочитанные строки документов и что с каждой стало."""

from __future__ import annotations

from collections import Counter
from pathlib import Path, PurePosixPath

import pandas as pd
import streamlit as st

from tender.config import work_dir
from tender.full_list import FullRow, State, load_full_rows
from tender.normalize import norm_text
from tender.review import name_with_mark, source_files, unit_or_dash
from tender.safe_store import check_ready
from tender.ui.rows import format_quantity
from tender.ui.source_view import render_source
from tender.ui.style import muted, page_title

__all__ = ["COLUMNS", "render", "visible_rows"]

_INTRO = (
    "Здесь все строки, которые программа прочитала в документах, вместе с повторами и лишним. "
    "Если строки нет в перечне, рядом написано почему. Чего нет и здесь, того программа не прочла."
)
_OLD_TEXT = (
    "Тендер обработан прежней версией программы, неразобранных строк здесь нет. Обработайте его заново."
)

#: Столбцы таблицы и их ширина в точках. Файл стоит сразу за количеством, чтобы был виден без прокрутки.
COLUMNS: dict[str, int] = {
    "Наименование": 380,
    "Ед.": 60,
    "Кол-во": 80,
    "Файл": 230,
    "Что со строкой": 150,
    "Почему": 380,
    "Место": 420,
}

_ALL = "Все"
_ROW_HEIGHT = 38
_VISIBLE_ROWS = 14

# Из этих файлов складывается экран: изменился любой — строки собираются заново.
_FILES = ("result.json", "positions.json", "rejected.json", "node_details.json", "leftovers.json", "edits.json")


@st.cache_data(max_entries=4, show_spinner="Собираю строки…")
def _load(folder: str, stamps: tuple[int, ...]) -> list[FullRow]:
    """Строки полного перечня; ``stamps`` в ключе кэша замечает новую обработку и правки."""
    return load_full_rows(folder)


def _stamps(folder: Path) -> tuple[int, ...]:
    paths = [folder / name for name in _FILES]
    return tuple(path.stat().st_mtime_ns if path.exists() else 0 for path in paths)


def _file(row: FullRow) -> str:
    """Файл, из которого взята строка."""
    return row.position.sources[0].file if row.position.sources else ""


def visible_rows(
    rows: list[FullRow], state: State | None = None, file: str = "", text: str = ""
) -> list[FullRow]:
    """Отбор строк: что со строкой стало, файл и слова из названия, причины или места."""
    needle = norm_text(text)
    return [
        row
        for row in rows
        if (state is None or row.state is state)
        and (not file or _file(row) == file)
        and (
            not needle
            or needle in norm_text(f"{name_with_mark(row.position)} {row.reason} {row.place}")
        )
    ]


def _frame(rows: list[FullRow]) -> pd.DataFrame:
    return pd.DataFrame(
        [
            (
                name_with_mark(row.position),
                unit_or_dash(row.position),
                format_quantity(row.position.quantity),
                source_files(row.position),
                row.state.value,
                row.reason,
                row.place,
            )
            for row in rows
        ],
        columns=list(COLUMNS),
    )


def _filters(slug: str, rows: list[FullRow]) -> list[FullRow]:
    """Поля отбора; возвращает подходящие строки."""
    counts = Counter(row.state for row in rows)
    state = st.segmented_control(
        "Что со строкой",
        [None, *(state for state in State if counts[state])],
        default=None,
        key=f"full-state-{slug}",
        format_func=lambda item: f"{_ALL}: {len(rows)}" if item is None else f"{item.value}: {counts[item]}",
        label_visibility="collapsed",
    )
    text, file = st.columns([3, 3], vertical_alignment="bottom")
    files = list(dict.fromkeys(name for row in rows if (name := _file(row))))
    chosen = file.selectbox(
        "Файл",
        ["", *files],
        key=f"full-file-{slug}",
        format_func=lambda path: PurePosixPath(path).name if path else _ALL,
    )
    needle = text.text_input("Поиск по названию, причине и месту", key="full-text")
    return visible_rows(rows, state, chosen, needle)


def _table(slug: str, rows: list[FullRow]) -> FullRow | None:
    """Таблица строк; возвращает выбранную."""
    # Ключ зависит от отбора: иначе выбранный номер указал бы на другую строку.
    key = f"full-table-{slug}-{hash(tuple((row.place, row.position.name) for row in rows))}"
    event = st.dataframe(
        _frame(rows),
        key=key,
        hide_index=True,
        on_select="rerun",
        selection_mode=["single-row", "single-cell"],
        row_height=_ROW_HEIGHT,
        height=_ROW_HEIGHT * (min(len(rows), _VISIBLE_ROWS) + 1) + 3,
        column_config={
            name: st.column_config.TextColumn(width=width, alignment="right" if name == "Кол-во" else None)
            for name, width in COLUMNS.items()
        },
    )
    selection = event.selection
    numbers = list(selection.rows) or [cell[0] for cell in selection.cells]
    return rows[numbers[0]] if numbers and numbers[0] < len(rows) else None


def render(slug: str | None) -> None:
    """Экран «Полный перечень» для выбранного тендера."""
    page_title("Полный перечень", "full")
    if not slug or not (work_dir(slug) / "result.json").is_file():
        st.info("Перечня ещё нет: сначала обработайте тендер.")
        return
    folder = work_dir(slug)
    try:
        check_ready(folder, for_export=True)
        rows = _load(str(folder), _stamps(folder))
    except ValueError as error:
        st.warning(str(error))
        return

    st.write(_INTRO)
    if not (folder / "leftovers.json").is_file():
        st.info(_OLD_TEXT)
    found = _filters(slug, rows)
    if not found:
        st.info("Нет строк по этим условиям.")
        return
    muted(f"Показано строк: {len(found)}. Нажмите на строку, чтобы увидеть её в документе.")
    row = _table(slug, found)
    if row is not None:
        with st.container(border=True, key="table-full-source"):
            if row.reason:
                muted(f"{row.state.value}. {row.reason}.")
            render_source(slug, row.position)
