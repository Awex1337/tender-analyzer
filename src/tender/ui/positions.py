"""Экран «Перечень»: таблица позиций, фильтры и выбор строки.

Таблица собирается из ``result.json`` и правок пользователя; цвет строки
подсвечивает расхождение количеств, спорность и оборудование Заказчика.
Выбор строки пока показывает только её наименование: панель источника и
форма правки появятся в следующих задачах.
"""

from __future__ import annotations

import streamlit as st
import pandas as pd

from tender.config import work_dir
from tender.edits import Edits, open_edits
from tender.review import (
    check_reasons,
    first_source,
    name_with_mark,
    needs_check,
    source_place,
    unit_or_dash,
)
from tender.rows import build_rows, filter_rows, format_quantity, row_color, row_mark
from tender.schema import Category, Position, PositionList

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
    """Виджеты отбора и их текущие значения."""
    only_check: bool = bool(st.toggle("Только требующие проверки", key="filter-check"))
    category: object | None = st.selectbox(
        "Категория",
        [None, Category.EQUIPMENT, Category.MATERIAL],
        key="filter-category",
        format_func=lambda value: "все" if value is None else CATEGORY_LABELS[value],
    )
    groups = sorted({position.group for position in positions if position.group})
    group: object | None = st.selectbox(
        "Группа",
        [None, *groups],
        key=f"filter-group-{slug}",
        format_func=lambda value: "все" if value is None else value,
    )
    text: str = str(st.text_input("Поиск", key="filter-text"))
    return only_check, category, group, text


def _render_details(slug: str, selected: object, stale: bool) -> None:
    """Карточка выбранной строки: пока только наименование позиции."""
    st.subheader(name_with_mark(selected.position))


def render(slug: str | None) -> None:
    """Таблица перечня тендера ``slug``, фильтры и выбор строки."""
    st.header("Перечень")
    if not slug or not (work_dir(slug) / "result.json").is_file():
        st.info("Перечня ещё нет: сначала обработайте тендер.")
        return

    if st.session_state.get("table-slug") not in (None, slug):
        bump()
    st.session_state["table-slug"] = slug

    positions, edits, stale = open_edits(work_dir(slug))
    if stale:
        st.warning("Перечень собран заново, правки относятся к прежней сборке.")
        edits = Edits(base=edits.base)

    rows = build_rows(positions, edits)
    checked = sum(1 for row in rows if needs_check(row.position))
    st.write(f"Позиций {len(rows)}, проверить {checked}")

    only_check, category, group, text = _filters(slug, positions)
    visible = filter_rows(rows, only_check, category, group, text)
    if not visible:
        st.info("Нет строк по этим условиям.")
        return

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
        return
    _render_details(slug, selected, stale)


main()
"""Экран «Перечень»: таблица позиций, фильтры и выбор строки.

Таблица собирается из ``result.json`` и правок пользователя; цвет строки
подсвечивает расхождение количеств, спорность и оборудование Заказчика.
Выбор строки пока показывает только его наименование: панель источника и
форма правки появятся в следующих задачах.
"""

from __future__ import annotations

import pandas as pd
import streamlit as st

from tender.config import work_dir
from tender.edits import Edits, open_edits
from tender.review import (
    check_reasons,
    first_source,
    name_with_mark,
    needs_check,
    source_place,
    unit_or_dash,
)
from tender.rows import build_rows, filter_rows, format_quantity, row_color, row_mark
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


def _filters(
    slug: str, positions: list[Position]
) -> tuple[bool, object | None, object | None, str]:
    """Виджеты отбора и их текущие значения."""
    only_check: bool = bool(st.toggle("Только требующие проверки", key="filter-check"))
    category: object | None = st.selectbox(
        "Категория",
        [None, Category.EQUIPMENT, Category.MATERIAL],
        key="filter-category",
        format_func=lambda value: "все" if value is None else CATEGORY_LABELS[value],
    )
    groups = sorted({position.group for position in positions if position.group})
    group: object | None = st.selectbox(
        "Группа",
        [None, *groups],
        key=f"filter-group-{slug}",
        format_func=lambda value: "все" if value is None else value,
    )
    text: str = str(st.text_input("Поиск", key="filter-text"))
    return only_check, category, group, text


def _render_details(slug: str, selected: object, stale: bool) -> None:
    """Карточка выбранной строки: пока только наименование позиции."""
    st.subheader(name_with_mark(selected.position))


def render(slug: str | None) -> None:
    """Таблица перечня тендера ``slug``, фильтры и выбор строки."""
    st.header("Перечень")
    if not slug or not (work_dir(slug) / "result.json").is_file():
        st.info("Перечня ещё нет: сначала обработайте тендер.")
        return

    if st.session_state.get("table-slug") not in (None, slug):
        bump()
    st.session_state["table-slug"] = slug

    positions, edits, stale = open_edits(work_dir(slug))
    if stale:
        st.warning("Перечень собран заново, правки относятся к прежней сборке.")
        edits = Edits(base=edits.base)

    rows = build_rows(positions, edits)
    checked = sum(1 for row in rows if needs_check(row.position))
    st.write(f"Позиций {len(rows)}, проверить {checked}")

    only_check, category, group, text = _filters(slug, positions)
    visible = filter_rows(rows, only_check, category, group, text)
    if not visible:
        st.info("Нет строк по этим условиям.")
        return

    event = st.dataframe(
        styled(table_frame(visible), visible),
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
        return
    _render_details(slug, selected, stale)
