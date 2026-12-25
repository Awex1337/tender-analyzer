"""Экран «Перечень»: таблица позиций, отбор, правка и выгрузка.

Таблица собирается из ``result.json`` и правок пользователя. Строки отмечаются
галочками или нажатием на ячейку; действия с ними стоят над таблицей, под ней —
форма правки и место в документе, откуда строка взята.
"""

from __future__ import annotations

import html
import json
from pathlib import Path

import pandas as pd
import streamlit as st

from tender.composition import check_composition
from tender.config import work_dir
from tender.edited_export import build_edited_xlsx
from tender.edits import Edits, open_edits, transfer_saved
from tender.ingest.inventory import load_inventory
from tender.leftovers import view_leftovers
from tender.problems import Problems, find_problems
from tender.review import check_reasons, first_source, needs_check, note_text, source_files, source_place, unit_or_dash
from tender.safe_store import check_ready
from tender.schema import SUPPLY_CATEGORIES, Position
from tender.ui.edit_form import CATEGORY_LABELS, render_form, render_toolbar
from tender.ui.edit_store import bump, update_journal
from tender.ui.extra import rejected_rows
from tender.ui.rows import (
    Part,
    Row,
    build_rows,
    filter_rows,
    format_quantity,
    part_rows,
    row_color,
    row_group,
    row_mark,
)
from tender.ui.source_view import render_source
from tender.ui.state import DOCUMENTS, REJECTED, go, set_error
from tender.ui.style import page_title

__all__ = ["render", "styled", "table_frame"]

# Порядок и названия столбцов таблицы перечня; после «Проверить» — сведения, видные при прокрутке.
COLUMNS: tuple[str, ...] = (
    "Наименование",
    "Марка",
    "Ед.",
    "Кол-во",
    "Файл",
    "Проверить",
    "Правка",
    "Категория",
    "Группа",
    "Примечание",
    "Источник",
)

# Ширина столбцов в точках.
_WIDTHS: dict[str, int] = {
    "Наименование": 300,
    "Марка": 150,
    "Ед.": 60,
    "Кол-во": 80,
    "Файл": 270,
    "Проверить": 260,
    "Правка": 100,
    "Категория": 120,
}

# Столбцы, которые в части перечня ничего не говорят: у всех строк там одно значение.
_HIDDEN: dict[Part, tuple[str, ...]] = {
    Part.SUPPLY: (),
    Part.WORKS: ("Категория",),
    Part.MACHINES: ("Категория", "Группа"),
}

# Как называется столбец «Группа» в части перечня.
_GROUP_LABELS = {Part.SUPPLY: "Группа", Part.WORKS: "Вид работ", Part.MACHINES: "Группа"}

# Что считает строка над таблицей.
_COUNT_LABELS = {Part.SUPPLY: "Позиций", Part.WORKS: "Работ", Part.MACHINES: "Машин"}

# Чего нет, если часть перечня пуста.
_EMPTY_TEXTS = {
    Part.SUPPLY: "Оборудования и материалов в документах не нашлось.",
    Part.WORKS: "Работ в перечне нет. Если тендер обработан прежней версией программы, обработайте его заново.",
    Part.MACHINES: "Машин в перечне нет. Если тендер обработан прежней версией программы, обработайте его заново.",
}

# Высота строки таблицы и сколько строк видно без прокрутки.
_ROW_HEIGHT = 38
_VISIBLE_ROWS = 14

# Фон строки, на ячейку которой нажали: галочкой её Streamlit не отмечает.
_OPENED_COLOR = "#263a5e"

# MIME-тип книги Excel.
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

# Предупреждение о неперенесённых правках.
LOST_TEXT = "Проверьте перенос. Изменилась строка или нет однозначной пары. История правок: "

# Что показать, если модель при обработке не работала.
_LLM_TEXTS = {
    "none": "Обработка шла без модели: часть позиций и категорий могла определиться хуже.",
    "broken": "Связь с моделью прерывалась: часть позиций и категорий могла определиться хуже.",
}


def _sentence(text: str) -> str:
    """Текст с заглавной буквы."""
    return text[:1].upper() + text[1:]


def table_frame(rows: list[Row]) -> pd.DataFrame:
    """Таблица перечня из строк главного экрана; пропуски заменяются пустой строкой."""
    return pd.DataFrame(
        [
            (
                row.position.name,
                row.position.mark or "",
                unit_or_dash(row.position),
                format_quantity(row.position.quantity),
                source_files(row.position),
                _sentence("; ".join(check_reasons(row.position))),
                _sentence(row_mark(row)),
                CATEGORY_LABELS.get(row.position.category, ""),
                row_group(row.position),
                note_text(row.position),
                source_place(first_source(row.position)),
            )
            for row in rows
        ],
        columns=list(COLUMNS),
    )


def styled(frame: pd.DataFrame, rows: list[Row], opened: int | None = None) -> pd.Styler:
    """Цвет причины проверки; строка Заказчика серая целиком, открытая — на синем фоне."""

    def paint(series: pd.Series) -> list[str]:
        row = rows[series.name]
        base = f"background-color: {_OPENED_COLOR};" if series.name == opened else ""
        color = row_color(row)
        whole = not needs_check(row.position)
        return [
            f"{base}color: {color}" if color and (whole or column == "Проверить") else base
            for column in series.index
        ]

    return frame.style.apply(paint, axis=1)


def _part(slug: str, rows: list[Row]) -> Part:
    """Переключатель частей перечня с числом строк в каждой."""
    counts = {part: len(part_rows(rows, part)) for part in Part}
    chosen = st.segmented_control(
        "Часть перечня",
        list(Part),
        default=Part.SUPPLY,
        required=True,
        key=f"part-{slug}",
        format_func=lambda part: f"{part.value}: {counts[part]}",
        label_visibility="collapsed",
        on_change=bump,
    )
    return chosen or Part.SUPPLY


def _filters(slug: str, rows: list[Row], part: Part) -> list[object]:
    """Поля отбора: только спорные, категория, группа, текст.

    Каждое поле сбрасывает номер таблицы через ``bump``, поэтому выбор
    строки не остаётся от прошлых условий отбора.
    """
    text, category, group, check = st.columns([3, 2, 2, 2.4], vertical_alignment="bottom")
    groups = sorted({row_group(row.position) for row in rows} - {""})
    only_check = check.checkbox("Только требующие проверки", key="filter-check", on_change=bump)
    chosen_category = chosen_group = None
    if part is Part.SUPPLY:
        chosen_category = category.selectbox(
            "Категория",
            ["", *SUPPLY_CATEGORIES],
            key="filter-category",
            format_func=lambda value: CATEGORY_LABELS.get(value, "Все"),
            on_change=bump,
        )
    if "Группа" not in _HIDDEN[part]:
        chosen_group = group.selectbox(
            _GROUP_LABELS[part],
            ["", *groups],
            key=f"filter-group-{slug}-{part.name}",
            format_func=lambda value: value or "Все",
            on_change=bump,
        )
    return [
        only_check,
        chosen_category or None,
        chosen_group or None,
        text.text_input("Поиск по названию и марке", key="filter-text", on_change=bump),
    ]


def _transfer(slug: str) -> None:
    """Перенести сохранённые правки на заново собранный перечень."""
    try:
        transfer_saved(work_dir(slug))
    except (ValueError, OSError) as error:
        set_error(error)
        return
    update_journal(slug)
    bump()


def _lost_warning(slug: str) -> None:
    """Предупреждение о строках, чьи правки не удалось перенести."""
    path = work_dir(slug) / "edits_lost.json"
    if path.exists():
        rows = json.loads(path.read_bytes())
        if rows:
            st.warning(LOST_TEXT + "; ".join(
                f"№{r['index'] + 1} {r['before']['name']} — {r.get('status', 'проверить')}" for r in rows))
            with st.expander("Прежние значения и правки для сверки"):
                st.json(rows)


def _download(slug: str, edits: Edits) -> None:
    """Кнопка скачивания книги; книга собирается заново только после правки."""
    signature = (slug, edits.base, edits.model_dump_json())
    saved = st.session_state.get("xlsx")
    if saved is None or saved[0] != signature:
        try:
            saved = (signature, build_edited_xlsx(slug))
        except (ValueError, OSError) as error:
            st.error(str(error))
            return
        st.session_state["xlsx"] = saved
    st.download_button(
        "Скачать xlsx",
        saved[1],
        file_name=f"{slug}.xlsx",
        mime=XLSX_MIME,
        key="download-xlsx",
        type="primary",
        on_click="ignore",
    )


def _open_left() -> None:
    """Перейти на вкладку «Не разобрано»."""
    st.session_state["open-left"] = True
    go(REJECTED)


def _left_link(folder: Path) -> None:
    """Сколько строк и таблиц программа увидела, но не прочла."""
    view = view_leftovers(folder)
    if view is None or not (view.check or view.sheets or view.gaps):
        return
    st.button(
        f"Не разобрано: строк {len(view.check)}, таблиц {len(view.sheets)}",
        key="link-left",
        type="tertiary",
        on_click=_open_left,
    )


def _doubtful_link(folder: Path) -> None:
    """Напоминание о файлах, которые человек ещё не проверил."""
    try:
        count = len(check_composition(load_inventory(folder / "inventory.json")).doubtful)
    except (OSError, ValueError):
        return
    if count:
        st.button(
            f"Проверьте файлы, из которых оборудование не взято: {count}",
            key="link-doubtful",
            type="tertiary",
            on_click=go,
            args=(DOCUMENTS,),
        )


def _problems(found: Problems) -> None:
    """Сводка над перечнем: из каких документов ничего не взято и как работала модель."""
    if found.llm != "ok":
        st.warning(_LLM_TEXTS[found.llm])
    parts = [
        ("не прочитано", "Не прочитаны", found.unread),
        ("прочитано, но позиций нет", "Прочитаны, но позиций в них не нашлось", found.empty),
        ("пропущено как копии", "Пропущены: это копии других документов", found.copies),
    ]
    counts = [f"{short} {len(items)}" for short, _, items in parts if items]
    if not counts:
        return
    with st.expander(f"Документы, из которых ничего не взято: {', '.join(counts)}"):
        for _, title, items in parts:
            if not items:
                continue
            lines = "".join(
                f'<div class="ta-file">{html.escape(path)}'
                f'<span class="ta-muted">{html.escape(f": {note}" if note else "")}</span></div>'
                for path, note in items
            )
            st.html(f'<div class="ta-name">{title}</div>{lines}')


def _clicked(selection: dict, table_no: int) -> int | None:
    """Номер строки, на ячейку которой нажали; ``None``, если работают галочки.

    Streamlit помнит ячейку и после галочек. Когда последнюю галочку сняли,
    старая ячейка выбором не считается: иначе «Удалить» убрало бы строку,
    которую пользователь не выбирал.
    """
    cells = [tuple(cell) for cell in selection.get("cells", [])]
    seen_table, had_rows, ignored = st.session_state.get("table-cell", (None, False, None))
    if seen_table != table_no:
        had_rows, ignored = False, None
    has_rows = bool(selection.get("rows"))
    if not has_rows:
        if had_rows:
            ignored = cells
        elif cells != ignored:
            ignored = None
    st.session_state["table-cell"] = (table_no, has_rows, ignored)
    return cells[0][0] if cells and not has_rows and cells != ignored else None


def _default_selection(visible: list[Row], table_no: int) -> dict:
    """Строка, которую надо открыть в новой таблице: её только что вставили или исправили.

    Она открывается как по нажатию, без галочки: если галочку поставить здесь,
    Streamlit после её снятия сам выбирает первую ячейку таблицы.
    """
    number, target = st.session_state.get("table-select", (None, None))
    rows = [i for i, row in enumerate(visible) if (row.index, row.added_no) == target]
    cells = [(rows[0], COLUMNS[0])] if number == table_no and rows else []
    return {"rows": [], "columns": [], "cells": cells}


def _table(visible: list[Row], part: Part) -> list[Row]:
    """Таблица отобранных строк; возвращает выбранные."""
    table_no = st.session_state.get("table-no", 0)
    default = _default_selection(visible, table_no)
    # Выбор берётся до таблицы: строку, на которую нажали, красит сама таблица.
    state = st.session_state.get(f"positions-{table_no}", {"selection": default})
    selection = state["selection"]
    clicked = _clicked(selection, table_no)
    st.dataframe(
        styled(table_frame(visible), visible, clicked),
        key=f"positions-{table_no}",
        hide_index=True,
        on_select="rerun",
        selection_mode=["multi-row", "single-cell"],
        selection_default={"selection": default},
        row_height=_ROW_HEIGHT,
        height=_ROW_HEIGHT * (min(len(visible), _VISIBLE_ROWS) + 1) + 3,
        column_order=[name for name in COLUMNS if name not in _HIDDEN[part]],
        column_config={
            name: st.column_config.TextColumn(
                _GROUP_LABELS[part] if name == "Группа" else name,
                width=_WIDTHS.get(name), alignment="right" if name == "Кол-во" else None
            )
            for name in COLUMNS
        },
    )
    numbers = sorted(selection["rows"]) or ([] if clicked is None else [clicked])
    return [visible[number] for number in numbers if number < len(visible)]


def _details(slug: str, row: Row, stale: bool) -> None:
    """Карточки выбранной строки: слева форма правки, справа источник позиции."""
    left, right = st.columns([3, 2])
    with left.container(border=True, key="table-edit"):
        if stale:
            st.info("Сначала перенесите правки.")
        else:
            render_form(slug, row, st.session_state.get("table-no", 0))
    with right.container(border=True, key="table-source"):
        render_source(slug, row.position)


def render(slug: str | None) -> None:
    """Перечень тендера ``slug``: сводка, отбор, таблица и правка строки."""
    title = page_title("Перечень", "positions")
    if not slug or not (work_dir(slug) / "result.json").is_file():
        st.info("Перечня ещё нет: сначала обработайте тендер.")
        return

    if st.session_state.get("table-slug") not in (None, slug):
        bump()
    st.session_state["table-slug"] = slug

    try:
        check_ready(work_dir(slug), for_export=True)
        positions, saved, stale = open_edits(work_dir(slug))
    except ValueError as error:
        st.warning(str(error))
        return
    edits = Edits(base=saved.base) if stale else saved
    rows = build_rows(positions, edits)
    part = _part(slug, rows)
    rows = part_rows(rows, part)
    checked = sum(needs_check(row.position) for row in rows)
    with st.container(horizontal=True, vertical_alignment="center", key="positions-summary"):
        st.markdown(f"{_COUNT_LABELS[part]} {len(rows)}, проверить {checked}.", width="content")
        st.button(
            f"Не вошло в перечень: {len(rejected_rows(work_dir(slug)))}",
            key="link-rejected",
            type="tertiary",
            on_click=go,
            args=(REJECTED,),
        )
        _left_link(work_dir(slug))
        _doubtful_link(work_dir(slug))

    if stale:
        st.warning("Перечень собран заново, правки относятся к прежней сборке.")
        st.button("Перенести правки", key="transfer-edits", on_click=_transfer, args=(slug,))
    else:
        with title:
            _download(slug, edits)
    _lost_warning(slug)
    _problems(find_problems(slug))

    visible = filter_rows(rows, *_filters(slug, rows, part))
    # Действия стоят над таблицей, а выбранные строки известны только после неё.
    toolbar = st.container()
    chosen: list[Row] = []
    if visible:
        chosen = _table(visible, part)
    else:
        st.info("Нет строк по этим условиям." if rows else _EMPTY_TEXTS[part])
    with toolbar:
        render_toolbar(slug, chosen, edits, stale=stale, part=part)
    if len(chosen) == 1:
        _details(slug, chosen[0], stale)
