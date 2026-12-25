"""Экран «Полный перечень»: все прочитанные строки документов и что с каждой стало."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pandas as pd
import streamlit as st

from tender.config import work_dir
from tender.full_list import FullRow, State, load_full_rows
from tender.review import name_with_mark, site_text, source_files, unit_or_dash
from tender.safe_store import check_ready
from tender.ui.places import first_place, open_column, open_labels
from tender.ui.rows import format_quantity, in_file, matches
from tender.ui.search import file_box, search_box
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

_OPEN = "Документ"
_SITE = "Объект"

#: Столбцы таблицы и их ширина в точках. Файл и причина видны без прокрутки.
COLUMNS: dict[str, int] = {
    "Наименование": 300,
    "Ед.": 50,
    "Кол-во": 70,
    _SITE: 130,
    "Файл": 170,
    _OPEN: 100,
    "Что со строкой": 140,
    "Почему": 380,
    "Место": 420,
}

#: Со столбцом «Объект» соседние уже: иначе причина уходит за край экрана.
_WITH_SITE = COLUMNS | {"Наименование": 230, "Файл": 120, "Что со строкой": 110}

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


def visible_rows(
    rows: list[FullRow], state: State | None = None, file: str | None = None, text: str = ""
) -> list[FullRow]:
    """Отбор строк: что со строкой стало, файл и слова из названия, марки или причины."""
    return [
        row
        for row in rows
        if (state is None or row.state is state)
        and in_file(row.position, file)
        and matches(text, name_with_mark(row.position), row.position.note, row.position.site, row.reason)
    ]


def _frame(rows: list[FullRow], labels: list[str]) -> pd.DataFrame:
    """Таблица строк; ``labels`` — надписи кнопок перехода к документу."""
    return pd.DataFrame(
        [
            (
                name_with_mark(row.position),
                unit_or_dash(row.position),
                format_quantity(row.position.quantity),
                site_text(row.position),
                source_files(row.position),
                label,
                row.state.value,
                row.reason,
                row.place,
            )
            for row, label in zip(rows, labels)
        ],
        columns=list(COLUMNS),
    )


def _filters(slug: str, rows: list[FullRow]) -> list[FullRow]:
    """Поля отбора; возвращает подходящие строки."""
    counts = Counter(row.state for row in rows)
    state = st.segmented_control(
        "Что со строкой",
        [_ALL, *(state for state in State if counts[state])],
        default=_ALL,
        required=True,
        key=f"full-state-{slug}",
        format_func=lambda item: f"{_ALL}: {len(rows)}" if item == _ALL else f"{item.value}: {counts[item]}",
        label_visibility="collapsed",
        persist_state="session",
    )
    search, by_file = st.columns([3, 2])
    with search:
        text = search_box("Поиск по названию, марке и причине", f"search-full-{slug}")
    with by_file:
        file = file_box((source.file for row in rows for source in row.position.sources), f"file-full-{slug}")
    return visible_rows(rows, None if state == _ALL else state, file, text)


def _table(slug: str, rows: list[FullRow], sites: bool) -> FullRow | None:
    """Таблица строк; возвращает выбранную. ``sites`` — в тендере несколько объектов."""
    # Ключ зависит от отбора: иначе выбранный номер указал бы на другую строку.
    key = f"full-table-{slug}-{hash(tuple((row.place, row.position.name) for row in rows))}"
    places = [first_place(row.position, name_with_mark(row.position)) for row in rows]
    event = st.dataframe(
        _frame(rows, open_labels(places)),
        key=key,
        hide_index=True,
        column_order=[name for name in COLUMNS if sites or name != _SITE],
        on_select="rerun",
        selection_mode=["single-row", "single-cell"],
        row_height=_ROW_HEIGHT,
        height=_ROW_HEIGHT * (min(len(rows), _VISIBLE_ROWS) + 1) + 3,
        column_config={
            name: st.column_config.TextColumn(width=width, alignment="right" if name == "Кол-во" else None)
            for name, width in (_WITH_SITE if sites else COLUMNS).items()
        }
        | {_OPEN: open_column(slug, f"{key}-open", places)},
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
    row = _table(slug, found, any(row.position.site for row in rows))
    if row is not None:
        with st.container(border=True, key="table-full-source"):
            if row.reason:
                muted(f"{row.state.value}. {row.reason}.")
            render_source(slug, row.position)
