"""Экран «Перечень»: таблица позиций, фильтры и выбор строки.

Таблица собирается из ``result.json`` и правок пользователя; цвет строки
подсвечивает расхождение количеств, спорность и оборудование Заказчика.
Выбор строки показывает её источник и форму правки; ниже — добавление новой
строки и подготовка книги перечня к скачиванию.
"""

from __future__ import annotations

import json
from tender.safe_store import check_ready
import pandas as pd
import streamlit as st

from tender.config import work_dir
from tender.edited_export import build_edited_xlsx
from tender.edits import Edits, open_edits, transfer_saved
from tender.review import (
    check_reasons,
    first_source,
    name_with_mark,
    needs_check,
    source_place,
    unit_or_dash,
)
from tender.ui.edit_form import render_add, render_form
from tender.ui.rows import build_rows, filter_rows, format_quantity, row_color, row_mark
from tender.ui.source_view import render_source
from tender.ui.state import set_error
from tender.schema import Category, Position

__all__ = ["CATEGORY_LABELS", "bump", "table_frame", "styled", "render"]

# Подписи категорий позиций в фильтре и в таблице.
CATEGORY_LABELS: dict[Category, str] = {
    Category.EQUIPMENT: "Оборудование",
    Category.MATERIAL: "Материал",
}

# Порядок и названия столбцов таблицы перечня.
COLUMNS: tuple[str, ...] = (
    "№",
    "Наименование",
    "Ед.",
    "Кол-во",
    "Что проверить",
    "Категория",
    "Группа",
    "Примечание",
    "Источник",
    "Правка",
)

# Цвет текста на подсвеченной строке: тёмный, чтобы читаться и в тёмной теме.
TEXT_COLOR = "#212529"

# MIME-тип книги Excel и имя файла выгрузки.
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

# Предупреждение о неперенесённых правках и подсказка о сборке книги.
LOST_TEXT = "Проверьте перенос. Изменилась строка или нет однозначной пары. История правок: "
PREPARE_HINT = "Книга собрана: можно скачать."


def bump() -> None:
    """Сменить номер таблицы: новый ключ виджета сбрасывает выбор строки."""
    st.session_state["table-no"] = st.session_state.get("table-no", 0) + 1


def table_frame(rows: list) -> pd.DataFrame:
    """Таблица перечня из строк главного экрана; пропуски заменяются пустой строкой."""
    data: dict[str, list[str]] = {name: [] for name in COLUMNS}
    for number, row in enumerate(rows, start=1):
        position = row.position
        data["№"].append(str(number))
        data["Наименование"].append(name_with_mark(position))
        data["Ед."].append(unit_or_dash(position))
        data["Кол-во"].append(format_quantity(position.quantity))
        data["Что проверить"].append("; ".join(check_reasons(position)))
        data["Категория"].append(CATEGORY_LABELS.get(position.category, ""))
        data["Группа"].append(position.group or "")
        data["Примечание"].append(position.note or "")
        data["Источник"].append(source_place(first_source(position)))
        data["Правка"].append(row_mark(row))
    return pd.DataFrame(data, columns=list(COLUMNS))


def styled(frame: pd.DataFrame, rows: list) -> pd.Styler:
    """Подсветка строк таблицы цветом признака позиции."""
    colors: list[str | None] = [row_color(row) for row in rows]

    def paint(series: pd.Series) -> list[str]:
        number = series.name
        if not isinstance(number, int) or not 0 <= number < len(colors):
            return [""] * len(series)
        color = colors[number]
        if color is None:
            return [""] * len(series)
        return [f"background-color: {color}; color: {TEXT_COLOR}"] * len(series)

    return frame.style.apply(paint, axis=1)


def _filters(slug: str, positions: list[Position]) -> tuple[bool, object | None, object | None, str]:
    """Виджеты отбора в четыре колонки и их текущие значения.

    Каждый виджет сбрасывает номер таблицы через ``bump``, поэтому выбор
    строки не остаётся от прошлых условий отбора.
    """
    cols = st.columns(4)
    with cols[0]:
        only_check: bool = bool(
            st.toggle("Только требующие проверки", key="filter-check", on_change=bump)
        )
    with cols[1]:
        category: object | None = st.selectbox(
            "Категория",
            [None, Category.EQUIPMENT, Category.MATERIAL],
            key="filter-category",
            format_func=lambda value: "все" if value is None else CATEGORY_LABELS[value],
            on_change=bump,
        )
    with cols[2]:
        groups = sorted({position.group for position in positions if position.group})
        group: object | None = st.selectbox(
            "Группа",
            [None, *groups],
            key=f"filter-group-{slug}",
            format_func=lambda value: "все" if value is None else value,
            on_change=bump,
        )
    with cols[3]:
        text: str = str(st.text_input("Поиск", key="filter-text", on_change=bump))
    return only_check, category, group, text


def _transfer(slug: str) -> None:
    """Перенести сохранённые правки на заново собранный перечень.

    Неперенесённые строки запоминаются по наименованию, чтобы показать их
    предупреждением при следующем запуске.
    """
    try:
        transfer_saved(work_dir(slug))
    except (ValueError, OSError) as error:
        set_error(error)
        return
    bump()


def _prepare(slug: str, signature: str) -> None:
    """Собрать книгу перечня и запомнить её вместе с подписью правок.

    Подпись входит в ключ кэша: после любой новой правки кнопка скачивания
    исчезает, пока книга не будет собрана заново.
    """
    try:
        data = build_edited_xlsx(slug)
    except (ValueError, OSError) as error:
        set_error(error)
        return
    st.session_state["xlsx"] = (signature, data)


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


def _download(slug: str, signature: str) -> None:
    """Кнопка скачивания книги, если она собрана для текущих правок."""
    saved = st.session_state.get("xlsx")
    if not isinstance(saved, tuple) or len(saved) != 2:
        return
    current, data = saved
    if current != signature:
        return
    st.download_button(
        "Скачать xlsx",
        data,
        file_name=f"{slug}.xlsx",
        mime=XLSX_MIME,
        key="download-xlsx",
    )
    st.caption(PREPARE_HINT)


def _render_details(slug: str, selected: object, table_no: int, stale: bool) -> None:
    """Карточка выбранной строки: слева форма правки, справа источник позиции."""
    left, right = st.columns(2)
    with left:
        if stale:
            st.info("Сначала перенесите правки.")
        else:
            render_form(slug, selected, table_no, bump)
    with right:
        render_source(slug, selected.position)


def _table(slug: str, visible: list, stale: bool) -> None:
    """Таблица отобранных строк и карточка выбранной строки."""
    frame = styled(table_frame(visible), visible)
    event = st.dataframe(
        frame,
        key=f"positions-{st.session_state.get('table-no', 0)}",
        hide_index=True,
        on_select="rerun",
        selection_mode="single-row",
    )

    selected = None
    for number in event.selection.rows:
        if number < len(visible):
            selected = visible[number]
            break
    if selected is None:
        st.caption("Выберите строку, чтобы увидеть источник и исправить её.")
    else:
        _render_details(slug, selected, st.session_state.get("table-no", 0), stale)


def render(slug: str | None) -> None:
    """Таблица перечня тендера ``slug``, фильтры и выбор строки."""
    st.header("Перечень")
    if not slug or not (work_dir(slug) / "result.json").is_file():
        st.info("Перечня ещё нет: сначала обработайте тендер.")
        return

    if st.session_state.get("table-slug") not in (None, slug):
        bump()
    st.session_state["table-slug"] = slug

    try:
        check_ready(work_dir(slug), for_export=True)
        positions, edits, stale = open_edits(work_dir(slug))
    except ValueError as error:
        st.warning(str(error))
        return
    if stale:
        st.warning("Перечень собран заново, правки относятся к прежней сборке.")
        st.button(
            "Перенести правки",
            key="transfer-edits",
            on_click=_transfer,
            args=(slug,),
        )
        edits = Edits(base=edits.base)
    _lost_warning(slug)

    rows = build_rows(positions, edits)
    checked = sum(1 for row in rows if needs_check(row.position))
    st.write(f"Позиций {len(rows)}, проверить {checked}")

    only_check, category, group, text = _filters(slug, positions)
    visible = filter_rows(rows, only_check, category, group, text)

    if not visible:
        st.info("Нет строк по этим условиям.")
    else:
        _table(slug, visible, stale)

    if not stale:
        render_add(slug, st.session_state.get("table-no", 0), bump)
        signature = (slug, edits.base, edits.model_dump_json())
        st.button(
            "Подготовить xlsx",
            key="prepare-xlsx",
            on_click=_prepare,
            args=(slug, signature),
        )
        _download(slug, signature)
