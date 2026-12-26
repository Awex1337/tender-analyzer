"""Экран «Перечень»: таблица позиций, отбор, правка и выгрузка.

Таблица собирается из ``result.json`` и правок пользователя. Строки отмечаются
галочками или нажатием на ячейку; действия с ними стоят над таблицей, под ней —
форма правки и место в документе, откуда строка взята.
"""

from __future__ import annotations

import html
import json
from collections import Counter
from collections.abc import Callable
from pathlib import Path

import pandas as pd
import streamlit as st

from tender.composition import check_composition
from tender.config import work_dir
from tender.edited_export import build_edited_xlsx
from tender.edits import Edits, open_edits, result_version
from tender.ingest.inventory import load_inventory
from tender.leftovers import view_leftovers
from tender.origin import Origin, TechFiles, load_tech_files, position_origin
from tender.problems import Problems, find_problems
from tender.review import (
    check_reasons,
    needs_check,
    note_text,
    site_text,
    source_files,
    unit_or_dash,
)
from tender.safe_store import check_ready
from tender.schema import SUPPLY_CATEGORIES
from tender.ui.branches import (
    TreeRow,
    closed_all,
    fold_labels,
    open_all,
    opened_keys,
    toggle_clicked,
    tree_rows,
)
from tender.ui.edit_form import CATEGORY_LABELS, render_form, render_toolbar
from tender.ui.edit_store import bump
from tender.ui.extra import rejected_rows
from tender.ui.full import show_dropped, show_left
from tender.ui.reset import render_reset
from tender.ui.rows import (
    NEEDS_CHECK_COLOR,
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
from tender.ui.scroll import same_table
from tender.ui.search import file_box, search_box
from tender.ui.selection import (
    chosen_numbers,
    current_row,
    forget_rows,
    set_current,
    start_selection,
    take_click,
)
from tender.ui.source_view import render_source
from tender.ui.state import DOCUMENTS, FULL, go
from tender.ui.style import OPENED_COLOR, XLSX_MIME, muted, page_title
from tender.ui.window import open_window, row_window

__all__ = ["render", "styled", "table_frame"]

# Порядок и названия столбцов таблицы перечня. Всё до «Проверить» помещается на экране
# ноутбука без прокрутки вправо, после него — сведения, видные при прокрутке.
COLUMNS: tuple[str, ...] = (
    "Наименование",
    "Состав",
    "Марка",
    "Кол-во",
    "Ед.",
    "Объект",
    "Файл",
    "Откуда",
    "Проверить",
    "Правка",
    "Категория",
    "Группа",
    "Примечание",
)

# Ширина столбцов в точках.
_WIDTHS: dict[str, int] = {
    "Наименование": 300,
    "Состав": 110,
    "Марка": 95,
    "Кол-во": 70,
    "Ед.": 55,
    "Объект": 130,
    "Файл": 150,
    "Откуда": 105,
    "Проверить": 190,
    "Правка": 100,
    "Категория": 120,
}

# Когда видны столбцы «Объект» или «Состав», остальные уже: «Проверить» должно остаться на экране.
_WIDTHS_ONE_MORE = _WIDTHS | {"Наименование": 240, "Объект": 110, "Файл": 130, "Проверить": 160}
_WIDTHS_TWO_MORE = _WIDTHS_ONE_MORE | {
    "Наименование": 200, "Состав": 100, "Марка": 80, "Кол-во": 65, "Ед.": 50, "Объект": 105, "Файл": 120,
    "Откуда": 100, "Проверить": 150,
}

# Столбцы, которые в части перечня ничего не говорят: у всех строк там одно значение.
_HIDDEN: dict[Part, tuple[str, ...]] = {
    Part.SUPPLY: (),
    Part.WORKS: ("Категория",),
    Part.MACHINES: ("Категория", "Группа"),
}

# Вид перечня: каждая строка отдельно или состав изделий свёрнут.
_DETAILED = "Подробный"
_FOLDED = "Укрупнённый"

_FOLDED_TEXT = "Ничего не удалено: нажмите «+» в столбце «Состав», чтобы увидеть строки."
_NO_BRANCHES_TEXT = (
    "Сворачивать нечего: в документах не указано, что во что входит. "
    "Если тендер обработан прежней версией программы, обработайте его заново."
)

# Отступ вложенной строки и заголовок, под которым стоят строки: самой позиции в перечне нет.
_INSIDE = "\u2003↳ "

# Как называется столбец «Группа» в части перечня.
_GROUP_LABELS = {Part.SUPPLY: "Группа", Part.WORKS: "Вид работ", Part.MACHINES: "Группа"}

# То же в отборе, когда группа не выбрана.
_ANY_GROUP = {Part.SUPPLY: "Все группы", Part.WORKS: "Все виды работ", Part.MACHINES: ""}

# Что считает строка над таблицей.
_COUNT_LABELS = {Part.SUPPLY: "Позиций", Part.WORKS: "Работ", Part.MACHINES: "Машин"}

# Чего нет, если часть перечня пуста.
_EMPTY_TEXTS = {
    Part.SUPPLY: "Оборудования и материалов в документах не нашлось.",
    Part.WORKS: "Работ в перечне нет. Если тендер обработан прежней версией программы, обработайте его заново.",
    Part.MACHINES: "Машин в перечне нет. Если тендер обработан прежней версией программы, обработайте его заново.",
}

# Поля отбора, которые сбрасываются, когда открыт другой тендер.
_FILTER_KEYS = ("filter-check", "filter-category", "filter-text", "filter-origin")

# Отбор по источнику: происхождение строки и подпись.
_ORIGIN_LABELS = {
    Origin.TECH: Origin.TECH.value,
    Origin.OTHER: "Из других документов, проверьте",
}
_ANY_ORIGIN = "Любой источник"

# Почему строки не делятся по источнику.
_NO_TECH_TEXT = (
    "Технического задания среди документов тендера нет, поэтому все строки взяты из других "
    "документов. Если оно есть, укажите его тип на экране «Документы»."
)
_EMPTY_TECH_TEXT = "Техническое задание в тендере есть, но ни одной строки этой части в нём не нашлось."

# Высота строки таблицы, на две строки текста, и сколько строк видно без прокрутки.
_ROW_HEIGHT = 66
_VISIBLE_ROWS = 20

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


def table_frame(
    rows: list[Row], tech: TechFiles = TechFiles(), tree: list[TreeRow] | None = None
) -> pd.DataFrame:
    """Таблица перечня из строк главного экрана; пропуски заменяются пустой строкой.

    ``tree`` — место тех же строк в дереве, когда перечень укрупнённый.
    """
    frame = pd.DataFrame(
        [
            (
                row.position.name,
                "",
                row.position.mark or "",
                format_quantity(row.position.quantity),
                unit_or_dash(row.position),
                site_text(row.position),
                source_files(row.position),
                position_origin(row.position, tech).value,
                _sentence("; ".join(check_reasons(row.position))),
                _sentence(row_mark(row)),
                CATEGORY_LABELS.get(row.position.category, ""),
                row_group(row.position),
                note_text(row.position),
            )
            for row in rows
        ],
        columns=list(COLUMNS),
    )
    if tree is None:
        return frame
    frame["Состав"] = fold_labels(tree)
    for number, item in enumerate(tree):
        if item.fold.inside:
            frame.loc[number, "Наименование"] = _INSIDE + item.row.position.name
        if item.fold.heading:
            frame.loc[number, ["Ед.", "Откуда", "Проверить", "Правка"]] = ""
        if item.fold.checks:
            own = frame.loc[number, "Проверить"]
            inner = f"{'в' if own else 'В'} составе: {item.fold.checks}"
            frame.loc[number, "Проверить"] = "; ".join(filter(None, (own, inner)))
    return frame


def styled(frame: pd.DataFrame, rows: list[Row], opened: int | None = None) -> pd.Styler:
    """Цвет причины проверки и строк не из технического задания.

    Строка Заказчика серая целиком, открытая — на синем фоне.
    """

    def paint(series: pd.Series) -> list[str]:
        row = rows[series.name]
        base = f"background-color: {OPENED_COLOR};" if series.name == opened else ""
        color = row_color(row)
        whole = not needs_check(row.position)

        def style(column: str) -> str:
            if color and (whole or column == "Проверить"):
                return f"{base}color: {color}"
            if column == "Откуда" and series[column] == Origin.OTHER.value:
                return f"{base}color: {NEEDS_CHECK_COLOR}"
            return base

        return [style(column) for column in series.index]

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
        persist_state="session",
    )
    return chosen or Part.SUPPLY


def _origin_note(rows: list[Row], tech: TechFiles) -> str:
    """Почему из технического задания нет ни одной строки; пусто, если они есть."""
    if not rows or not tech.known:
        return ""
    if not tech.found:
        return _NO_TECH_TEXT
    if any(position_origin(row.position, tech) is Origin.TECH for row in rows):
        return ""
    return _EMPTY_TECH_TEXT


def _filters(slug: str, rows: list[Row], part: Part, tech: TechFiles) -> list[Row]:
    """Поля отбора и строки, которые под них подходят.

    Каждое поле сбрасывает номер таблицы через ``bump``, поэтому выбор
    строки не остаётся от прошлых условий отбора.
    """
    text, file = st.columns([3, 2])
    with text:
        query = search_box("Поиск по названию и марке", "filter-text", bump)
    with file:
        by_file = file_box(
            (source.file for row in rows for source in row.position.sources),
            f"filter-file-{slug}-{part.name}",
            bump,
        )
    # Место занимают только нужные поля, иначе между ними остаются дыры.
    widths = {
        "category": 2 if part is Part.SUPPLY else 0,
        "group": 2 if "Группа" not in _HIDDEN[part] else 0,
        "origin": 3 if tech.found else 0,
        "check": 2.2,
    }
    shown = [name for name, width in widths.items() if width]
    fields = dict(
        zip(shown, st.columns([widths[name] for name in shown], vertical_alignment="center"))
    )
    groups = sorted({row_group(row.position) for row in rows} - {""})
    only_check = fields["check"].checkbox(
        "Только требующие проверки", key="filter-check", on_change=bump, persist_state="session"
    )
    chosen_category = chosen_group = None
    if "category" in fields:
        chosen_category = fields["category"].selectbox(
            "Категория",
            ["", *SUPPLY_CATEGORIES],
            key="filter-category",
            format_func=lambda value: CATEGORY_LABELS.get(value, "Все категории"),
            label_visibility="collapsed",
            on_change=bump,
            persist_state="session",
        )
    if "group" in fields:
        chosen_group = fields["group"].selectbox(
            _GROUP_LABELS[part],
            ["", *groups],
            key=f"filter-group-{slug}-{part.name}",
            format_func=lambda value: value or _ANY_GROUP[part],
            label_visibility="collapsed",
            on_change=bump,
            persist_state="session",
        )
    chosen_origin = ""
    if "origin" in fields:
        counts = Counter(position_origin(row.position, tech) for row in rows)
        chosen_origin = fields["origin"].selectbox(
            "Откуда",
            ["", *_ORIGIN_LABELS],
            key="filter-origin",
            format_func=lambda value: f"{_ORIGIN_LABELS[value]}: {counts[value]}"
            if value
            else _ANY_ORIGIN,
            label_visibility="collapsed",
            on_change=bump,
            persist_state="session",
        )
    found = filter_rows(
        rows, only_check, chosen_category or None, chosen_group or None, query, by_file
    )
    if not chosen_origin:
        return found
    return [row for row in found if position_origin(row.position, tech) is chosen_origin]


def _lost_warning(slug: str) -> None:
    """Кнопка со строками, чьи правки не удалось перенести или надо проверить."""
    path = work_dir(slug) / "edits_lost.json"
    rows = json.loads(path.read_bytes()) if path.exists() else []
    if not rows:
        return
    with st.popover(
        f"Проверьте перенос правок: {len(rows)}", type="tertiary", icon=":material/warning:", key="positions-lost"
    ):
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
    """Перейти к неразобранному в «Полном перечне»."""
    show_left()
    go(FULL)


def _open_dropped(slug: str) -> None:
    """Перейти к отсеянным строкам в «Полном перечне»."""
    show_dropped(slug)
    go(FULL)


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
            f"Проверьте файлы: {count}",
            key="link-doubtful",
            help="Из этих файлов оборудование не взято: посмотрите, не ошиблась ли программа",
            type="tertiary",
            on_click=go,
            args=(DOCUMENTS,),
        )


def _notes(found: Problems, origin: str) -> None:
    """Кнопка с замечаниями: как работала модель, есть ли техническое задание, из чего ничего не взято.

    Замечания спрятаны под кнопку, чтобы таблица помещалась на экран.
    """
    parts = [
        ("Не прочитаны", found.unread),
        ("Прочитаны, но позиций в них не нашлось", found.empty),
        ("Пропущены: это копии других документов", found.copies),
    ]
    parts = [(title, items) for title, items in parts if items]
    texts = [text for text in (_LLM_TEXTS.get(found.llm, ""), origin) if text]
    if not parts and not texts:
        return
    files = sum(len(items) for _, items in parts)
    label = f"Ничего не взято из файлов: {files}" if files else "Замечания"
    with st.popover(
        label, type="tertiary", icon=":material/warning:" if texts else None, key="positions-notes"
    ):
        for text in texts:
            st.warning(text)
        for title, items in parts:
            lines = "".join(
                f'<div class="ta-file">{html.escape(path)}'
                f'<span class="ta-muted">{html.escape(f": {note}" if note else "")}</span></div>'
                for path, note in items
            )
            st.html(f'<div class="ta-name">{title}: {len(items)}</div>{lines}')


def _memory(slug: str) -> str:
    """Имя, под которым запомнены выбранные строки тендера."""
    return f"positions-{slug}"


# Заголовок размеров: такой строки в перечне нет, открывать нечего.
_HEADING = (None, None)


def _ident(row: Row) -> tuple[int | None, int | None]:
    return row.index, row.added_no


def _fold_column(slug: str, table_no: int, tree: list[TreeRow], width: int) -> object:
    """Столбец с кнопкой, которая раскрывает и сворачивает ветку.

    Таблица остаётся та же, иначе она прокрутилась бы к началу. Номера строк при этом
    сдвигаются, поэтому прежний выбор снимается.
    """
    key = f"positions-fold-{table_no}"

    def clicked() -> None:
        toggle_clicked(slug, key, tree)
        st.session_state[f"positions-{table_no}"] = {"selection": {"rows": [], "columns": [], "cells": []}}

    return st.column_config.ButtonColumn("Состав", width=width, type="tertiary", key=key, on_click=clicked)


def _table(
    slug: str,
    visible: list[Row],
    part: Part,
    tech: TechFiles,
    sites: bool,
    shown: str,
    tree: list[TreeRow] | None = None,
) -> list[Row]:
    """Таблица отобранных строк; возвращает выбранные.

    ``sites`` — в тендере несколько объектов, ``shown`` — какой отбор показан, ``tree`` — место строк в укрупнённом перечне.
    """
    table_no = st.session_state.get("table-no", 0)
    key = f"positions-{table_no}"
    name = _memory(slug)
    idents = [_ident(row) for row in visible]
    default = start_selection(name, key, idents)
    if take_click(name, key, idents, default):
        if current_row(name) == _HEADING:
            set_current(name, None)
        else:
            open_window(name, current_row(name))
    current = current_row(name)
    painted = idents.index(current) if current in idents else None
    hidden = {*_HIDDEN[part], *(() if tech.found else ("Откуда",)), *(() if sites else ("Объект",))}
    if tree is None:
        hidden.add("Состав")
    widths = (_WIDTHS, _WIDTHS_ONE_MORE, _WIDTHS_TWO_MORE)[sites + (tree is not None)]
    event = st.dataframe(
        styled(table_frame(visible, tech, tree), visible, painted),
        key=key,
        hide_index=True,
        on_select="rerun",
        selection_mode=["multi-row", "single-cell"],
        selection_default={"selection": default},
        row_height=_ROW_HEIGHT,
        height=_ROW_HEIGHT * (min(len(visible), _VISIBLE_ROWS) + 1) + 3,
        column_order=[name for name in COLUMNS if name not in hidden],
        column_config={
            column: _fold_column(slug, table_no, tree, widths["Состав"])
            if column == "Состав" and tree is not None
            else st.column_config.TextColumn(
                _GROUP_LABELS[part] if column == "Группа" else column,
                width=widths.get(column), alignment="right" if column == "Кол-во" else None
            )
            for column in COLUMNS
        },
    )
    same_table(key, shown, len(visible), painted)
    return [visible[number] for number in chosen_numbers(name, event.selection, idents) if _is_row(visible, tree, number)]


def _is_row(rows: list[Row], tree: list[TreeRow] | None, number: int) -> bool:
    """Не заголовок ли это: у общего названия размеров самой позиции в перечне нет."""
    return tree is None or not tree[number].fold.heading


def _view() -> bool:
    """Выбор вида перечня; ``True`` — укрупнённый."""
    view = st.segmented_control(
        "Вид перечня",
        [_DETAILED, _FOLDED],
        default=_DETAILED,
        required=True,
        key="positions-view-kind",
        label_visibility="collapsed",
        width="content",
        on_change=bump,
        persist_state="session",
    )
    return view == _FOLDED


def _tree(slug: str, rows: list[Row], visible: list[Row]) -> list[TreeRow]:
    """Строки укрупнённого перечня и кнопки, которые раскрывают все ветки сразу."""
    with st.container(horizontal=True, vertical_alignment="center", key="positions-view"):
        tree, keys = tree_rows(rows, visible, opened_keys(slug))
        opened = opened_keys(slug) & keys

        def change(action: Callable[..., None], *args: object) -> None:
            action(slug, *args)
            bump()

        st.button("Раскрыть все", key="branches-open", disabled=opened == keys, on_click=change, args=(open_all, keys))
        st.button("Свернуть все", key="branches-close", disabled=not opened, on_click=change, args=(closed_all,))
        inside = sum(item.fold.parts for item in tree if item.fold.key is not None)
        text = f"Веток {len(keys)}, строк в них {inside}. {_FOLDED_TEXT}" if keys else _NO_BRANCHES_TEXT
        st.html(f'<div class="ta-muted">{text}</div>', width="content")
    return tree


def _details(slug: str, row: Row, stale: bool, sites: bool) -> None:
    """Содержимое окна: слева объект, если их несколько, и правка строки, справа её место в документе."""
    left, right = st.columns([2, 3])
    with left:
        if sites:
            muted(f"Объект: {site_text(row.position)}")
        if stale:
            st.info("Сначала решите, что делать с правками к прежней сборке: над таблицей есть кнопки.")
        else:
            render_form(slug, row, st.session_state.get("table-no", 0))
    with right:
        render_source(slug, row.position)


def _forget_old(slug: str) -> None:
    """Перечень собрали заново: номера строк в нём другие, прежний выбор и ветки не годятся."""
    key = f"positions-version-{slug}"
    version = result_version(work_dir(slug) / "result.json")
    if st.session_state.get(key) not in (None, version):
        forget_rows(_memory(slug))
        closed_all(slug)
        bump()
    st.session_state[key] = version


def _same_filter(slug: str, part: Part, tree: bool) -> str:
    """Что показывает таблица: пока отбор тот же, место прокрутки сохраняется и после правки."""
    keys = (*_FILTER_KEYS, f"filter-file-{slug}-{part.name}", f"filter-group-{slug}-{part.name}")
    return repr((slug, part.name, tree, *(str(st.session_state.get(key) or "") for key in keys)))


def render(slug: str | None) -> None:
    """Перечень тендера ``slug``: сводка, отбор, таблица и правка строки."""
    with st.container(gap="xsmall"):
        _screen(slug)


def _screen(slug: str | None) -> None:
    title = page_title("Перечень", "positions")
    if not slug or not (work_dir(slug) / "result.json").is_file():
        st.info("Перечня ещё нет: сначала обработайте тендер.")
        return

    if st.session_state.get("table-slug") not in (None, slug):
        for key in _FILTER_KEYS:
            st.session_state.pop(key, None)
        bump()
    st.session_state["table-slug"] = slug

    try:
        check_ready(work_dir(slug), for_export=True)
        _forget_old(slug)
        positions, saved, stale = open_edits(work_dir(slug))
    except ValueError as error:
        st.warning(str(error))
        return
    edits = Edits(base=saved.base) if stale else saved
    rows = build_rows(positions, edits)
    sites = any(row.position.site for row in rows)
    tech = load_tech_files(work_dir(slug))
    with st.container(horizontal=True, horizontal_alignment="distribute", key="positions-parts"):
        part = _part(slug, rows)
        rows = part_rows(rows, part)
        folded = _view() if part is Part.SUPPLY and rows else False
    checked = sum(needs_check(row.position) for row in rows)
    with st.container(horizontal=True, vertical_alignment="center", key="positions-summary"):
        st.markdown(f"{_COUNT_LABELS[part]} {len(rows)}, проверить {checked}.", width="content")
        st.button(
            f"Не вошло в перечень: {len(rejected_rows(work_dir(slug)))}",
            key="link-rejected",
            type="tertiary",
            on_click=_open_dropped,
            args=(slug,),
        )
        _left_link(work_dir(slug))
        _doubtful_link(work_dir(slug))
        _notes(find_problems(slug), _origin_note(rows, tech))
        _lost_warning(slug)

    render_reset(slug, saved.count, stale=stale)
    if not stale:
        with title:
            _download(slug, edits)
    visible = _filters(slug, rows, part, tech)
    if rows and len(visible) < len(rows):
        muted(f"Показано строк: {len(visible)} из {len(rows)}.")
    tree = _tree(slug, rows, visible) if folded else None
    listed = visible if tree is None else [item.row for item in tree]
    # Действия стоят над таблицей, а выбранные строки известны только после неё.
    toolbar = st.container()
    chosen: list[Row] = []
    if listed:
        chosen = _table(slug, listed, part, tech, sites, _same_filter(slug, part, tree is not None), tree)
    else:
        st.info("Нет строк по этим условиям." if rows else _EMPTY_TEXTS[part])
    with toolbar:
        render_toolbar(slug, chosen, edits, stale=stale, on_open=lambda row: open_window(_memory(slug), _ident(row)), part=part, folded=tree is not None)
    real = [row for number, row in enumerate(listed) if _is_row(listed, tree, number)]
    row_window(
        _memory(slug),
        [_ident(row) for row in real],
        lambda number: _details(slug, real[number], stale, sites),
        moved="Прежней строки в таблице уже нет, показана следующая.",
    )
