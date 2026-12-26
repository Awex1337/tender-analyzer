"""Экран «Полный перечень»: все прочитанные строки документов и что с каждой стало.

Рядом, на вкладках, то, что программа не разобрала, и состав узлов.
"""

from __future__ import annotations

import hashlib
import html
from collections import Counter
from pathlib import Path

import pandas as pd
import streamlit as st

from tender.assemble.store import read_json_list
from tender.config import work_dir
from tender.edits import open_edits
from tender.export.full_xlsx import full_xlsx
from tender.full_list import FullRow, State, load_full_rows
from tender.leftovers import view_leftovers
from tender.review import name_with_mark, site_text, source_files, unit_or_dash
from tender.safe_store import check_ready
from tender.schema import NodeDetail
from tender.ui.edit_store import can_undo, undo
from tender.ui.extra import (
    DELETED_GROUP,
    GROUPS,
    ReasonGroup,
    RejectedRow,
    nodes_tab,
    reason_group,
    rejected_rows,
    restore,
    show_restored,
)
from tender.ui.left_tab import TAB_LEFT, left_files, render_left
from tender.ui.rows import format_quantity, in_file, matches
from tender.ui.scroll import same_table
from tender.ui.search import file_box, search_box
from tender.ui.selection import chosen_numbers, current_row, start_selection, take_click
from tender.ui.source_view import render_source
from tender.ui.style import OPENED_COLOR, XLSX_MIME, muted, page_title
from tender.ui.tabs import remember_tab, remembered_tabs
from tender.ui.window import open_window, row_window

__all__ = ["COLUMNS", "render", "show_dropped", "show_left", "visible_rows"]

_INTRO = (
    "Здесь все прочитанные строки, с повторами и лишним. Если строки нет в перечне, написано почему. "
    "Чего нет здесь, того программа не прочла."
)
_OLD_TEXT = (
    "Тендер обработан прежней версией программы, неразобранных строк здесь нет. Обработайте его заново."
)

_SITE = "Объект"

#: Столбцы таблицы и их ширина в точках: всё помещается на экране ноутбука. Место
#: в документе показывает окно строки.
COLUMNS: dict[str, int] = {
    "Наименование": 300,
    "Ед.": 50,
    "Кол-во": 70,
    _SITE: 100,
    "Файл": 150,
    "Что со строкой": 120,
    "Почему": 300,
}

#: Со столбцом «Объект» соседние уже: иначе причина уходит за край экрана.
_WITH_SITE = COLUMNS | {"Наименование": 250, "Файл": 120, "Почему": 280}

_TABS_KEY = "full-tabs"
_TAB_ROWS = "Все строки"
_TAB_NODES = "Состав узлов"
_LABELS = (_TAB_ROWS, TAB_LEFT, _TAB_NODES)

_ALL = "Все"
# Высота строки на две строки текста.
_ROW_HEIGHT = 66
_VISIBLE_ROWS = 20

# Из этих файлов складывается экран: изменился любой — строки собираются заново.
_FILES = ("result.json", "positions.json", "rejected.json", "node_details.json", "leftovers.json", "edits.json")


#: Строки экрана и те из них, которые можно вернуть, по их месту хранения.
_Loaded = tuple[list[FullRow], dict[tuple[str, int], RejectedRow]]


@st.cache_data(max_entries=4, show_spinner="Собираю строки…")
def _load(folder: str, stamps: tuple[int, ...]) -> _Loaded:
    """Строки полного перечня; ``stamps`` в ключе кэша замечает новую обработку и правки."""
    return load_full_rows(folder), {row[:2]: row for row in rejected_rows(folder)}


def _stamps(folder: Path) -> tuple[int, ...]:
    paths = [folder / name for name in _FILES]
    return tuple(path.stat().st_mtime_ns if path.exists() else 0 for path in paths)


def _group(row: FullRow, can_return: dict[tuple[str, int], RejectedRow]) -> ReasonGroup | None:
    """Почему строка отсеяна, с объяснением; ``None`` у остальных строк."""
    found = can_return.get(row.origin)
    return reason_group(found[2].reason) if found is not None else None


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


def _frame(rows: list[FullRow]) -> pd.DataFrame:
    """Таблица строк."""
    return pd.DataFrame(
        [
            (
                name_with_mark(row.position),
                unit_or_dash(row.position),
                format_quantity(row.position.quantity),
                site_text(row.position),
                source_files(row.position),
                row.state.value,
                row.reason,
            )
            for row in rows
        ],
        columns=list(COLUMNS),
    )


def _painted(frame: pd.DataFrame, current: int | None) -> pd.DataFrame | pd.Styler:
    """Таблица с закрашенной открытой строкой."""
    if current is None:
        return frame
    color = f"background-color: {OPENED_COLOR}"
    return frame.style.apply(lambda row: [color if row.name == current else ""] * len(row), axis=1)


def _state_key(slug: str) -> str:
    return f"full-state-{slug}"


def _reason_key(slug: str) -> str:
    return f"full-reason-{slug}"


def _search_key(slug: str) -> str:
    return f"search-full-{slug}"


def _file_key(slug: str) -> str:
    return f"file-full-{slug}"


def show_dropped(slug: str) -> None:
    """Открыть на экране все отсеянные строки. Вызывать с другого экрана, из ``on_click``."""
    remember_tab(_TABS_KEY, _LABELS.index(_TAB_ROWS))
    st.session_state[_state_key(slug)] = State.DROPPED
    st.session_state[_reason_key(slug)] = ""
    st.session_state[_search_key(slug)] = ""
    st.session_state[_file_key(slug)] = ""


def show_left() -> None:
    """Открыть на экране вкладку «Не разобрано». Вызывать с другого экрана, из ``on_click``."""
    remember_tab(_TABS_KEY, _LABELS.index(TAB_LEFT))


def _state_filter(slug: str, rows: list[FullRow], can_return: dict[tuple[str, int], RejectedRow]) -> list[FullRow]:
    """Отбор по тому, что стало со строкой, а у отсеянных ещё и по причине."""
    counts = Counter(row.state for row in rows)
    place = st.container(horizontal=True, vertical_alignment="center", key="full-states")
    state = place.segmented_control(
        "Что со строкой",
        [_ALL, *(state for state in State if counts[state])],
        default=_ALL,
        required=True,
        key=_state_key(slug),
        format_func=lambda item: f"{_ALL}: {len(rows)}" if item == _ALL else f"{item.value}: {counts[item]}",
        label_visibility="collapsed",
        width="content",
        persist_state="session",
    )
    if state != State.DROPPED:
        return rows if state == _ALL else [row for row in rows if row.state is state]
    dropped = [row for row in rows if row.state is State.DROPPED]
    groups = Counter(group for row in dropped if (group := _group(row, can_return)) is not None)
    # Порядок причин постоянный, поэтому нужную легко найти глазами.
    order = [group for group in (*GROUPS, DELETED_GROUP) if group in groups]
    order += [group for group in groups if group not in order]
    by_title = {group.title: group for group in order}
    chosen = st.session_state.get(_reason_key(slug), "")
    options = ["", *by_title]
    # Число строк входит в ключ: иначе у выбранной причины осталось бы прежнее число.
    title = place.selectbox(
        "Причина",
        options,
        index=options.index(chosen) if chosen in options else 0,
        key=f"{_reason_key(slug)}-{len(rows)}-{len(dropped)}",
        format_func=lambda item: f"{item}: {groups[by_title[item]]}" if item else f"Все причины: {len(dropped)}",
        filter_mode="contains",
        label_visibility="collapsed",
    )
    st.session_state[_reason_key(slug)] = title
    if not title:
        return dropped
    muted(by_title[title].why)
    return [row for row in dropped if _group(row, can_return) == by_title[title]]


def _idents(rows: list[FullRow]) -> list[tuple[str, str, int]]:
    """По чему узнаётся строка: место, название и который раз они встретились."""
    seen: Counter[tuple[str, str]] = Counter()
    result = []
    for row in rows:
        key = (row.place, name_with_mark(row.position))
        result.append((*key, seen[key]))
        seen[key] += 1
    return result


def _table(slug: str, rows: list[FullRow], sites: bool) -> list[int]:
    """Таблица строк; возвращает номера выбранных. ``sites`` — в тендере несколько объектов."""
    idents = _idents(rows)
    # Ключ зависит от отбора: иначе выбранный номер указал бы на другую строку.
    key = f"full-table-{hashlib.sha256(repr((slug, idents)).encode()).hexdigest()[:16]}"
    name = _memory(slug)
    default = start_selection(name, key, idents)
    if take_click(name, key, idents, default):
        open_window(name, current_row(name))
    current = current_row(name)
    painted = idents.index(current) if current in idents else None
    event = st.dataframe(
        _painted(_frame(rows), painted),
        key=key,
        hide_index=True,
        column_order=[column for column in COLUMNS if sites or column != _SITE],
        on_select="rerun",
        selection_mode=["multi-row", "single-cell"],
        selection_default={"selection": default},
        row_height=_ROW_HEIGHT,
        height=_ROW_HEIGHT * (min(len(rows), _VISIBLE_ROWS) + 1) + 3,
        column_config={
            column: st.column_config.TextColumn(width=width, alignment="right" if column == "Кол-во" else None)
            for column, width in (_WITH_SITE if sites else COLUMNS).items()
        },
    )
    same_table(key, key, len(rows), painted)
    return chosen_numbers(name, event.selection, idents)


def _memory(slug: str) -> str:
    """Имя, под которым запомнены выбранные строки тендера."""
    return f"full-{slug}"


def _toolbar(
    slug: str, found: list[FullRow], numbers: list[int], can_return: dict[tuple[str, int], RejectedRow]
) -> None:
    """Сколько строк выбрано, возврат отсеянных в перечень и отмена последнего действия."""
    _, edits, stale = open_edits(work_dir(slug))
    chosen = [found[number] for number in numbers]
    back = [can_return[row.origin] for row in chosen if row.origin in can_return]
    everything = [can_return[row.origin] for row in found if row.origin in can_return]
    text = "Нажмите на строку, чтобы открыть её, или отметьте несколько"
    if stale:
        text = "Сначала решите на экране «Перечень», что делать с правками к прежней сборке"
    elif chosen:
        text = f"Выбрано строк: {len(chosen)}"
        if len(back) < len(chosen):
            text += f", отсеянных из них {len(back)}"
    with st.container(
        horizontal=True, horizontal_alignment="distribute", vertical_alignment="center", key="toolbar"
    ):
        st.markdown(text, width="content")
        with st.container(horizontal=True, width="content"):
            if len(chosen) == 1:
                st.button(
                    "Открыть", key="window-open", on_click=open_window, args=(_memory(slug), _idents(found)[numbers[0]])
                )
            st.button(
                f"Вернуть в перечень: {len(back)}" if len(back) > 1 else "Вернуть в перечень",
                key="full-restore",
                type="primary",
                disabled=stale or not back,
                on_click=restore,
                args=(slug, back),
            )
            # Все сразу возвращают, только когда на экране одни отсеянные: иначе неясно, что вернётся.
            if everything and len(everything) == len(found) and not chosen:
                st.button(
                    f"Вернуть все найденные: {len(everything)}",
                    key="full-restore-all",
                    disabled=stale,
                    on_click=restore,
                    args=(slug, everything),
                )
            action = None if stale else can_undo(slug, edits)
            st.button(
                "Отменить",
                key="full-undo",
                disabled=action is None,
                help=f"Отменить: {action}" if action else None,
                on_click=undo,
                args=(slug,),
            )


def _details(
    slug: str, row: FullRow, can_return: dict[tuple[str, int], RejectedRow], stale: bool, sites: bool
) -> None:
    """Содержимое окна: слева объект, если их несколько, что со строкой и возврат, справа её место в документе."""
    left, right = st.columns([2, 3])
    amount = " ".join(filter(None, (format_quantity(row.position.quantity), row.position.unit)))
    group = _group(row, can_return)
    with left:
        if sites:
            muted(f"Объект: {site_text(row.position)}")
        st.html(
            f'<div class="ta-name">{html.escape(name_with_mark(row.position))}</div>'
            f"<div>{html.escape(amount or 'Без количества')}</div>"
        )
        st.html(
            f'<div class="ta-name">{html.escape(row.state.value)}</div>'
            f'<div class="ta-file">{html.escape(row.reason)}</div>'
            f'<div class="ta-muted">{html.escape(group.why if group else "")}</div>'
        )
        if group is not None:
            st.button(
                "Вернуть в перечень",
                key="window-restore",
                type="primary",
                disabled=stale,
                on_click=restore,
                args=(slug, [can_return[row.origin]]),
            )
    with right:
        render_source(slug, row.position)


def _rows_tab(
    slug: str, rows: list[FullRow], found: list[FullRow], can_return: dict[tuple[str, int], RejectedRow]
) -> None:
    """Вкладка «Все строки»: отбор, таблица и окно строки."""
    show_restored()
    found = _state_filter(slug, found, can_return)
    if not found:
        st.info("Нет строк по этим условиям.")
        return
    # Действия стоят над таблицей, а выбранные строки известны только после неё.
    toolbar = st.container()
    sites = any(row.position.site for row in rows)
    numbers = _table(slug, found, sites)
    with toolbar:
        _toolbar(slug, found, numbers, can_return)
    stale = open_edits(work_dir(slug))[2]
    row_window(
        _memory(slug),
        _idents(found),
        lambda number: _details(slug, found[number], can_return, stale, sites),
        moved="Прежней строки в таблице уже нет, показана следующая.",
    )


def render(slug: str | None) -> None:
    """Экран «Полный перечень» для выбранного тендера."""
    with st.container(gap="xsmall"):
        _screen(slug)


def _screen(slug: str | None) -> None:
    title = page_title("Полный перечень", "full")
    if not slug or not (work_dir(slug) / "result.json").is_file():
        st.info("Перечня ещё нет: сначала обработайте тендер.")
        return
    folder = work_dir(slug)
    try:
        check_ready(folder, for_export=True)
        rows, can_return = _load(str(folder), _stamps(folder))
    except ValueError as error:
        st.warning(str(error))
        return

    with title:
        # Книга собирается по нажатию: в ней бывает больше тысячи строк.
        st.download_button(
            "Скачать xlsx",
            lambda: full_xlsx(rows),
            file_name=f"{slug}-full.xlsx",
            mime=XLSX_MIME,
            key="download-full",
            type="primary",
            on_click="ignore",
            help="Все строки экрана, поиск и отбор на файл не влияют",
        )
    muted(_INTRO)
    if not (folder / "leftovers.json").is_file():
        st.info(_OLD_TEXT)

    left = view_leftovers(folder)
    details = read_json_list(folder / "node_details.json", NodeDetail)
    files = {source.file for row in rows for source in row.position.sources}
    files |= {source.file for detail in details for source in detail.position.sources}
    search, by_file = st.columns([3, 2])
    with search:
        text = search_box("Поиск по названию, марке и причине", _search_key(slug))
    with by_file:
        file = file_box(files | left_files(left), _file_key(slug))

    tab_rows, tab_left, tab_nodes = remembered_tabs(_LABELS, _TABS_KEY)
    with tab_rows, st.container(gap="xsmall"):
        _rows_tab(slug, rows, visible_rows(rows, None, file, text), can_return)
    with tab_left:
        render_left(slug, left, text, file)
    with tab_nodes:
        nodes_tab(slug, details, text, file)
