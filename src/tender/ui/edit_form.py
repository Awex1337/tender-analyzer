"""Форма правки строки перечня и добавления новой строки.

Правки никогда не пишутся в ``result.json``: они складываются в ``edits.json``
рядом и накладываются на перечень при выгрузке. Виджеты не обёрнуты в
``st.form``, поэтому каждая кнопка меняет данные через ``on_click``.
"""

from __future__ import annotations

from typing import Callable

import streamlit as st

from tender.config import work_dir
from tender.edits import Edits, RowEdit, open_edits, save_edits, set_row
from tender.edited_export import STALE_TEXT
from tender.schema import Category, Position
from tender.ui.rows import Row, format_quantity, parse_quantity
from tender.ui.state import set_error

__all__ = ["render_form", "render_add"]

# Подписи категорий в форме правки и в форме добавления.
CATEGORY_LABELS: dict[Category, str] = {
    Category.EQUIPMENT: "Оборудование",
    Category.MATERIAL: "Материал",
}

# Категория по умолчанию, когда у позиции она не определена.
DEFAULT_CATEGORY = Category.MATERIAL

# Сообщение о пустом наименовании.
BAD_NAME = "Введите наименование"

# Подсказка о расхождении количеств в документах.
CONFLICT_TEXT = "Количества в документах расходятся: "


def _store(slug: str, bump: Callable[[], None], change: Callable[[list[Position], Edits], Edits]) -> None:
    """Записать правки тендера ``slug`` и сбросить номер таблицы.

    Устаревшие правки не сохраняются: вместо записи показывается ошибка.
    Любая ошибка уходит в ``set_error``, файл правок остаётся прежним.
    """
    wd = work_dir(slug)
    try:
        positions, edits, stale = open_edits(wd)
        if stale:
            raise ValueError(STALE_TEXT)
        save_edits(wd / "edits.json", change(positions, edits))
    except (ValueError, OSError) as error:
        set_error(error)
        return
    bump()


def _values(row_id: str) -> dict:
    """Значения полей формы правки из ``session_state`` по ключу ``row_id``.

    Returns:
        Словарь с ключами ``name``, ``mark``, ``unit``, ``note``, ``quantity``
        и ``category``.

    Raises:
        ValueError: Наименование пустое или количество не разобрано.
    """
    name = str(st.session_state[f"edit-name-{row_id}"]).strip()
    if not name:
        raise ValueError(BAD_NAME)
    return {
        "name": name,
        "mark": str(st.session_state[f"edit-mark-{row_id}"]).strip() or None,
        "unit": str(st.session_state[f"edit-unit-{row_id}"]).strip() or None,
        "note": str(st.session_state[f"edit-note-{row_id}"]).strip() or None,
        "quantity": parse_quantity(str(st.session_state[f"edit-quantity-{row_id}"])),
        "category": st.session_state[f"edit-category-{row_id}"],
    }


def _row_id(row: Row, table_no: int) -> str:
    """Ключ виджетов строки: номер таблицы и номер позиции в перечне."""
    if row.index is not None:
        return f"{table_no}-{row.index}"
    return f"{table_no}-a{row.added_no}"


def _current(positions: list[Position], edits: Edits, index: int) -> Position:
    """Сохранённая версия строки ``index``: ``after`` правки или исходная позиция.

    Берётся из файла правок, а не из ``row.position``: у проверенной строки
    флаги уже очищены, и их сохранение потеряло бы исходные признаки.
    """
    row = next((item for item in edits.rows if item.index == index), None)
    if row is None:
        return positions[index]
    return row.after or row.before


def _save_row(slug: str, bump: Callable[[], None], row: Row, table_no: int) -> None:
    """Записать изменённые поля строки перечня в правки.

    Строка из ``result.json`` правится через ``set_row``, добавленная позиция —
    заменой своей записи в ``edits.added``.
    """
    row_id = _row_id(row, table_no)

    def change(positions: list[Position], edits: Edits) -> Edits:
        values = _values(row_id)
        if row.index is not None:
            current = _current(positions, edits, row.index)
            return set_row(
                edits,
                row.index,
                positions[row.index],
                after=current.model_copy(update=values),
            )
        assert row.added_no is not None
        added_no = row.added_no
        result = edits.model_copy(deep=True)
        if 0 <= added_no < len(result.added):
            result.added[added_no] = result.added[added_no].model_copy(update=values)
        return result

    _store(slug, bump, change)


def _check_row(slug: str, bump: Callable[[], None], row: Row) -> None:
    """Отметить строку перечня как проверенную."""
    assert row.index is not None

    def change(positions: list[Position], edits: Edits) -> Edits:
        return set_row(edits, row.index, positions[row.index], checked=True)

    _store(slug, bump, change)


def _delete_row(slug: str, bump: Callable[[], None], row: Row) -> None:
    """Убрать строку перечня или добавленную позицию."""
    if row.index is not None:
        index = row.index

        def change(positions: list[Position], edits: Edits) -> Edits:
            return set_row(edits, index, positions[index], deleted=True)

        _store(slug, bump, change)
        return

    assert row.added_no is not None
    added_no = row.added_no

    def change(positions: list[Position], edits: Edits) -> Edits:
        result = edits.model_copy(deep=True)
        if 0 <= added_no < len(result.added):
            result.added.pop(added_no)
        return result

    _store(slug, bump, change)


def _reset_row(slug: str, bump: Callable[[], None], row: Row) -> None:
    """Вернуть строку перечня к исходному виду: снять правку, галочку и удаление."""
    assert row.index is not None
    index = row.index

    def change(positions: list[Position], edits: Edits) -> Edits:
        return set_row(edits, index, positions[index], after=positions[index], checked=False, deleted=False)

    _store(slug, bump, change)


def _buttons(
    row: Row, row_id: str, slug: str, table_no: int, bump: Callable[[], None]
) -> None:
    """Кнопки действий над строкой в одну горизонтальную колонку."""
    with st.container(horizontal=True):
        st.button(
            "Сохранить",
            key=f"edit-save-{row_id}",
            on_click=_save_row,
            args=(slug, bump, row, table_no),
        )
        if row.index is not None:
            st.button(
                "Проверено",
                key=f"edit-check-{row_id}",
                on_click=_check_row,
                args=(slug, bump, row),
            )
        st.button(
            "Удалить",
            key=f"edit-delete-{row_id}",
            on_click=_delete_row,
            args=(slug, bump, row),
        )
        if row.index is not None:
            st.button(
                "Вернуть как было",
                key=f"edit-reset-{row_id}",
                on_click=_reset_row,
                args=(slug, bump, row),
            )


def render_form(slug: str, row: Row, table_no: int, bump: Callable[[], None]) -> None:
    """Форма правки выбранной строки: поля позиции и кнопки действий.

    Args:
        slug: Имя тендера, к которому относятся правки.
        row: Строка главного экрана, которую правят.
        table_no: Номер таблицы; входит в ключи виджетов, чтобы при смене
            отбора или перечня в форме остались значения новой строки.
        bump: Колбэк смены номера таблицы после записи правок.
    """
    row_id = _row_id(row, table_no)
    position = row.position

    st.subheader("Правка строки")
    st.text_input("Наименование", value=position.name, key=f"edit-name-{row_id}")
    st.text_input("Марка", value=position.mark or "", key=f"edit-mark-{row_id}")
    st.text_input("Единица", value=position.unit or "", key=f"edit-unit-{row_id}")
    st.text_input(
        "Количество",
        value=format_quantity(position.quantity),
        key=f"edit-quantity-{row_id}",
    )
    st.selectbox(
        "Категория",
        [Category.EQUIPMENT, Category.MATERIAL],
        key=f"edit-category-{row_id}",
        index=[Category.EQUIPMENT, Category.MATERIAL].index(
            position.category or DEFAULT_CATEGORY
        ),
        format_func=lambda value: CATEGORY_LABELS[value],
    )
    st.text_area("Примечание", value=position.note or "", key=f"edit-note-{row_id}")

    if position.qty_conflict:
        st.warning(
            CONFLICT_TEXT
            + "; ".join(f"{file}: {value}" for file, value in position.quantity_by_source.items())
        )

    _buttons(row, row_id, slug, table_no, bump)


def render_add(slug: str, table_no: int, bump: Callable[[], None]) -> None:
    """Свёрнутая форма добавления новой строки в перечень тендера ``slug``."""
    with st.expander("Добавить строку"):
        st.text_input("Наименование", key=f"add-name-{table_no}")
        st.text_input("Единица", key=f"add-unit-{table_no}")
        st.text_input("Количество", key=f"add-quantity-{table_no}")
        st.selectbox(
            "Категория",
            [Category.EQUIPMENT, Category.MATERIAL],
            key=f"add-category-{table_no}",
            format_func=lambda value: CATEGORY_LABELS[value],
        )
        st.button(
            "Добавить",
            key=f"add-save-{table_no}",
            on_click=_add_row,
            args=(slug, bump, table_no),
        )


def _add_row(slug: str, bump: Callable[[], None], table_no: int) -> None:
    """Добавить новую позицию в конец ``edits.added``."""

    def change(positions: list[Position], edits: Edits) -> Edits:
        name = str(st.session_state[f"add-name-{table_no}"]).strip()
        if not name:
            raise ValueError(BAD_NAME)
        result = edits.model_copy(deep=True)
        result.added.append(
            Position(
                name=name,
                unit=str(st.session_state[f"add-unit-{table_no}"]).strip() or None,
                quantity=parse_quantity(str(st.session_state[f"add-quantity-{table_no}"])),
                category=st.session_state[f"add-category-{table_no}"],
            )
        )
        return result

    _store(slug, bump, change)
