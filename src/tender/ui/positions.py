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
from tender.edits import Edits, open_edits, transfer_saved
from tender.ingest.inventory import load_inventory
from tender.leftovers import view_leftovers
from tender.origin import Origin, TechFiles, load_tech_files, position_origin
from tender.problems import Problems, find_problems
from tender.review import check_reasons, first_source, name_with_mark, needs_check, note_text, site_text, source_files, source_place, unit_or_dash
from tender.safe_store import check_ready
from tender.schema import SUPPLY_CATEGORIES, Position
from tender.ui.branches import TreeRow, closed_all, fold_labels, open_all, opened_keys, toggle_clicked, tree_rows
from tender.ui.edit_form import CATEGORY_LABELS, render_form, render_toolbar
from tender.ui.edit_store import bump, update_journal
from tender.ui.extra import rejected_rows
from tender.ui.places import Place, first_place, open_column, open_labels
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
from tender.ui.search import file_box, search_box
from tender.ui.source_view import render_source
from tender.ui.state import DOCUMENTS, REJECTED, go, set_error
from tender.ui.style import muted, page_title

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
    "Документ",
    "Откуда",
    "Проверить",
    "Правка",
    "Категория",
    "Группа",
    "Примечание",
    "Источник",
)

# Ширина столбцов в точках.
_WIDTHS: dict[str, int] = {
    "Наименование": 240,
    "Состав": 110,
    "Марка": 95,
    "Кол-во": 70,
    "Ед.": 55,
    "Объект": 130,
    "Файл": 150,
    "Документ": 100,
    "Откуда": 105,
    "Проверить": 190,
    "Правка": 100,
    "Категория": 120,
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

_FOLDED_TEXT = (
    "Свёрнуто то, что по документам входит в изделие, и размеры под общим названием. "
    "Ничего не удалено: нажмите «+» в столбце «Состав», чтобы увидеть строки."
)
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
_VISIBLE_ROWS = 10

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


def _places(rows: list[Row]) -> list[Place | None]:
    """Места строк в документах; у добавленной вручную места нет."""
    return [first_place(row.position, name_with_mark(row.position)) for row in rows]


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
                label,
                position_origin(row.position, tech).value,
                _sentence("; ".join(check_reasons(row.position))),
                _sentence(row_mark(row)),
                CATEGORY_LABELS.get(row.position.category, ""),
                row_group(row.position),
                note_text(row.position),
                source_place(first_source(row.position)),
            )
            for row, label in zip(rows, open_labels(_places(rows)))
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
        base = f"background-color: {_OPENED_COLOR};" if series.name == opened else ""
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


def _origin_note(rows: list[Row], tech: TechFiles) -> None:
    """Сказать, если из технического задания нет ни одной строки: иначе неясно, почему."""
    if not rows or not tech.known:
        return
    if not tech.found:
        muted(_NO_TECH_TEXT)
    elif not any(position_origin(row.position, tech) is Origin.TECH for row in rows):
        muted(_EMPTY_TECH_TEXT)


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


def _remember(row: Row) -> None:
    """Запомнить открытую строку: на неё вернёмся из документа."""
    st.session_state["table-last"] = (
        st.session_state.get("table-no", 0),
        (row.index, row.added_no),
    )


def _fold_column(slug: str, table_no: int, tree: list[TreeRow]) -> object:
    """Столбец с кнопкой, которая раскрывает и сворачивает ветку.

    Таблица остаётся та же, иначе она прокрутилась бы к началу. Номера строк при этом
    сдвигаются, поэтому прежний выбор снимается.
    """
    key = f"positions-fold-{table_no}"

    def clicked() -> None:
        toggle_clicked(slug, key, tree)
        st.session_state[f"positions-{table_no}"] = {"selection": {"rows": [], "columns": [], "cells": []}}

    return st.column_config.ButtonColumn("Состав", width=_WIDTHS["Состав"], type="tertiary", key=key, on_click=clicked)


def _table(
    slug: str,
    visible: list[Row],
    part: Part,
    tech: TechFiles,
    sites: bool,
    tree: list[TreeRow] | None = None,
) -> list[Row]:
    """Таблица отобранных строк; возвращает выбранные.

    ``sites`` — в тендере несколько объектов, ``tree`` — место строк в укрупнённом перечне.
    """
    table_no = st.session_state.get("table-no", 0)
    if f"positions-{table_no}" not in st.session_state:
        # Таблица создаётся заново: на экран вернулись. Открыть ту же строку, что была.
        last = st.session_state.pop("table-last", (None, None))
        if last[0] == table_no:
            st.session_state["table-select"] = last
    default = _default_selection(visible, table_no)
    # Выбор берётся до таблицы: строку, на которую нажали, красит сама таблица.
    state = st.session_state.get(f"positions-{table_no}", {"selection": default})
    selection = state["selection"]
    clicked = _clicked(selection, table_no)
    hidden = {*_HIDDEN[part], *(() if tech.found else ("Откуда",)), *(() if sites else ("Объект",))}
    if tree is None:
        hidden.add("Состав")
    opener = open_column(
        slug, f"positions-open-{table_no}", _places(visible), lambda number: _remember(visible[number])
    )
    st.dataframe(
        styled(table_frame(visible, tech, tree), visible, clicked),
        key=f"positions-{table_no}",
        hide_index=True,
        on_select="rerun",
        selection_mode=["multi-row", "single-cell"],
        selection_default={"selection": default},
        row_height=_ROW_HEIGHT,
        height=_ROW_HEIGHT * (min(len(visible), _VISIBLE_ROWS) + 1) + 3,
        column_order=[name for name in COLUMNS if name not in hidden],
        column_config={
            name: opener
            if name == "Документ"
            else _fold_column(slug, table_no, tree)
            if name == "Состав" and tree is not None
            else st.column_config.TextColumn(
                _GROUP_LABELS[part] if name == "Группа" else name,
                width=_WIDTHS.get(name), alignment="right" if name == "Кол-во" else None
            )
            for name in COLUMNS
        },
    )
    numbers = sorted(selection["rows"]) or ([] if clicked is None else [clicked])
    chosen = [
        visible[number]
        for number in numbers
        if number < len(visible) and not (tree and tree[number].fold.heading)
    ]
    if len(chosen) == 1:
        _remember(chosen[0])
    else:
        st.session_state.pop("table-last", None)
    return chosen


def _tree(slug: str, rows: list[Row], visible: list[Row]) -> list[TreeRow] | None:
    """Выбор вида перечня; строки укрупнённого или ``None``, если выбран подробный."""
    with st.container(horizontal=True, vertical_alignment="center", key="positions-view"):
        view = st.segmented_control(
            "Вид перечня",
            [_DETAILED, _FOLDED],
            default=_DETAILED,
            required=True,
            key="positions-view-kind",
            label_visibility="collapsed",
            on_change=bump,
            persist_state="session",
        )
        if view != _FOLDED:
            return None
        tree, keys = tree_rows(rows, visible, opened_keys(slug))
        opened = opened_keys(slug) & keys

        def change(action: Callable[..., None], *args: object) -> None:
            action(slug, *args)
            bump()

        st.button("Раскрыть все", key="branches-open", disabled=opened == keys, on_click=change, args=(open_all, keys))
        st.button("Свернуть все", key="branches-close", disabled=not opened, on_click=change, args=(closed_all,))
    if keys:
        inside = sum(item.fold.parts for item in tree if item.fold.key is not None)
        muted(f"{_FOLDED_TEXT} Веток {len(keys)}, строк в них {inside}.")
    else:
        muted(_NO_BRANCHES_TEXT)
    return tree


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
        for key in _FILTER_KEYS:
            st.session_state.pop(key, None)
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
    sites = any(row.position.site for row in rows)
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

    tech = load_tech_files(work_dir(slug))
    _origin_note(rows, tech)
    visible = _filters(slug, rows, part, tech)
    if rows and len(visible) < len(rows):
        muted(f"Показано строк: {len(visible)} из {len(rows)}.")
    tree = _tree(slug, rows, visible) if part is Part.SUPPLY and rows else None
    listed = visible if tree is None else [item.row for item in tree]
    # Действия стоят над таблицей, а выбранные строки известны только после неё.
    toolbar = st.container()
    chosen: list[Row] = []
    if listed:
        chosen = _table(slug, listed, part, tech, sites, tree)
    else:
        st.info("Нет строк по этим условиям." if rows else _EMPTY_TEXTS[part])
    with toolbar:
        render_toolbar(slug, chosen, edits, stale=stale, part=part, folded=tree is not None)
    if len(chosen) == 1:
        _details(slug, chosen[0], stale)
