"""Правка строки перечня, вставка, удаление и отмена.

Правки никогда не пишутся в ``result.json``: они складываются в ``edits.json``
рядом и накладываются на перечень при выгрузке. Виджеты не обёрнуты в
``st.form``, поэтому каждая кнопка меняет данные через ``on_click``.
"""

from __future__ import annotations

from collections.abc import Callable

import streamlit as st

from tender.edits import Edits, delete_rows, insert_position, set_row, take_apart
from tender.schema import Category, Position
from tender.ui.edit_store import can_undo, change_edits, save_change, select_after, undo
from tender.ui.rows import Part, Row, format_quantity, parse_quantity
from tender.ui.style import count_text

__all__ = ["CATEGORY_LABELS", "render_form", "render_toolbar"]

# Подписи категорий в фильтре, таблице и формах.
CATEGORY_LABELS: dict[Category, str] = {
    Category.EQUIPMENT: "Оборудование",
    Category.MATERIAL: "Материал",
    Category.WORK: "Работа",
    Category.MACHINE: "Машина",
}

# Категория по умолчанию, когда у позиции она не определена.
DEFAULT_CATEGORY = Category.MATERIAL

# Категория новой строки, если рядом нет выбранной.
_NEW_CATEGORY = {
    Part.SUPPLY: DEFAULT_CATEGORY,
    Part.WORKS: Category.WORK,
    Part.MACHINES: Category.MACHINE,
}

# Сообщение о пустом наименовании.
BAD_NAME = "Введите наименование"

# Подсказка о расхождении количеств в документах.
CONFLICT_TEXT = "Количества в документах расходятся: "

_CHANGED_TEXT = "Перечень изменился в другой вкладке. Обновите страницу."


def _fields(
    prefix: str, ident: str, position: Position | None, category: Category | None
) -> None:
    """Поля строки; ``position`` заполняет их, ``category`` выбирает категорию."""
    st.text_input(
        "Наименование", value=position.name if position else "", key=f"{prefix}-name-{ident}"
    )
    mark, unit, quantity = st.columns(3)
    mark.text_input(
        "Марка", value=(position.mark if position else None) or "", key=f"{prefix}-mark-{ident}"
    )
    unit.text_input(
        "Единица", value=(position.unit if position else None) or "", key=f"{prefix}-unit-{ident}"
    )
    quantity.text_input(
        "Количество",
        value=format_quantity(position.quantity) if position else "",
        key=f"{prefix}-quantity-{ident}",
    )
    left, note = st.columns([1, 2])
    options = list(CATEGORY_LABELS)
    left.selectbox(
        "Категория",
        options,
        key=f"{prefix}-category-{ident}",
        index=options.index(category or DEFAULT_CATEGORY),
        format_func=CATEGORY_LABELS.__getitem__,
    )
    note.text_input(
        "Примечание", value=(position.note if position else None) or "", key=f"{prefix}-note-{ident}"
    )


def _values(prefix: str, ident: str) -> dict:
    """Значения полей строки.

    Raises:
        ValueError: Наименование пустое или количество не разобрано.
    """

    def text(field: str) -> str:
        return str(st.session_state[f"{prefix}-{field}-{ident}"]).strip()

    if not text("name"):
        raise ValueError(BAD_NAME)
    return {
        "name": text("name"),
        "mark": text("mark") or None,
        "unit": text("unit") or None,
        "note": text("note") or None,
        "quantity": parse_quantity(text("quantity")),
        "category": st.session_state[f"{prefix}-category-{ident}"],
    }


def _row_id(row: Row, table_no: int) -> str:
    """Ключ виджетов строки: номер таблицы и номер позиции в перечне."""
    if row.index is not None:
        return f"{table_no}-{row.index}"
    return f"{table_no}-a{row.added_no}"


def _require_same(edits: Edits, rows: list[Row]) -> None:
    """Номера добавленных строк сдвигаются при вставке: проверить, что строки те же."""
    for row in rows:
        if row.added_no is None:
            continue
        if (
            row.added_no >= len(edits.added)
            or edits.added[row.added_no].plain() != row.position
        ):
            raise ValueError(_CHANGED_TEXT)


def _current(positions: list[Position], edits: Edits, index: int) -> Position:
    """Сохранённая версия строки ``index``: ``after`` правки или исходная позиция.

    Берётся из файла правок, а не из ``row.position``: у проверенной строки
    флаги уже очищены, и их сохранение потеряло бы исходные признаки.
    """
    row = next((item for item in edits.rows if item.index == index), None)
    if row is None:
        return positions[index]
    return row.after or row.before


def _save_row(slug: str, row: Row, table_no: int) -> None:
    """Записать изменённые поля строки перечня в правки."""

    def change(positions: list[Position], edits: Edits) -> Edits:
        values = _values("edit", _row_id(row, table_no))
        if row.index is not None:
            current = _current(positions, edits, row.index)
            return set_row(
                edits,
                row.index,
                positions[row.index],
                after=current.model_copy(update=values),
            )
        _require_same(edits, [row])
        result = edits.model_copy(deep=True)
        result.added[row.added_no] = result.added[row.added_no].model_copy(update=values)
        return result

    if change_edits(slug, "правка строки", change):
        select_after(slug, (row.index, row.added_no))


def _check_row(slug: str, row: Row) -> None:
    """Отметить строку перечня как проверенную."""

    def change(positions: list[Position], edits: Edits) -> Edits:
        return set_row(edits, row.index, positions[row.index], checked=True)

    if change_edits(slug, "отметка «Проверено»", change):
        select_after(slug, (row.index, None))


def _reset_row(slug: str, row: Row) -> None:
    """Вернуть строку перечня к исходному виду: снять правку, галочку и удаление."""

    def change(positions: list[Position], edits: Edits) -> Edits:
        before = positions[row.index]
        return set_row(edits, row.index, before, after=before, checked=False, deleted=False)

    if change_edits(slug, "возврат строки как было", change):
        select_after(slug, (row.index, None))


def _delete(slug: str, rows: list[Row]) -> None:
    """Удалить выбранные строки; их вернёт «Отменить» или «Полный перечень»."""

    def change(positions: list[Position], edits: Edits) -> Edits:
        _require_same(edits, rows)
        return delete_rows(
            edits,
            positions,
            [row.index for row in rows if row.index is not None],
            [row.added_no for row in rows if row.added_no is not None],
        )

    number = count_text(len(rows), "строки", "строк", "строк")
    change_edits(slug, f"удаление {number}", change)


def _take_apart(slug: str, rows: list[Row], apart: bool) -> None:
    """Вынести строки из состава или вернуть обратно."""

    def change(positions: list[Position], edits: Edits) -> Edits:
        _require_same(edits, rows)
        result = take_apart(
            edits, positions, [row.index for row in rows if row.index is not None], apart=apart
        )
        for row in rows:
            if row.added_no is not None:
                result.added[row.added_no].branch = None
        return result

    if change_edits(slug, "вынос из состава" if apart else "возврат в состав", change) and len(rows) == 1:
        select_after(slug, (rows[0].index, rows[0].added_no))


def _apart_button(slug: str, chosen: list[Row], stale: bool) -> None:
    """Кнопка укрупнённого перечня: выбранные строки вынести или вернуть, если их уже вынесли."""
    back = bool(chosen) and all(row.apart for row in chosen)
    st.button(
        "Вернуть в состав" if back else "Вынести из состава",
        key="rows-apart",
        disabled=stale or not chosen or not (back or all(row.position.branch for row in chosen)),
        help="Строка, которая входит в изделие или стоит под общим названием, встанет в перечне отдельно.",
        on_click=_take_apart,
        args=(slug, chosen, not back),
    )


@st.dialog("Новая строка", width="medium")
def _insert_dialog(slug: str, anchor: Row | None, above: bool, part: Part) -> None:
    """Поля новой строки; после сохранения она встаёт рядом с выбранной."""
    if anchor is None:
        st.caption("Строка встанет в конец перечня.")
    else:
        st.caption(f"Строка встанет {'выше' if above else 'ниже'} строки «{anchor.position.name}».")
    ident = str(st.session_state.get("table-no", 0))
    # Рядом с оборудованием обычно вставляют оборудование; сменить категорию можно в поле.
    _fields("add", ident, None, anchor.position.category if anchor else _NEW_CATEGORY[part])
    if not st.button("Добавить", type="primary", key="add-save"):
        return

    numbers: list[int] = []

    def change(positions: list[Position], edits: Edits) -> Edits:
        _require_same(edits, [anchor] if anchor else [])
        result, number = insert_position(
            edits,
            Position(**_values("add", ident)),
            index=anchor.index if anchor else None,
            added_no=anchor.added_no if anchor else None,
            above=above,
        )
        numbers.append(number)
        return result

    try:
        save_change(slug, "вставка строки", change)
    except (ValueError, OSError) as error:
        st.error(str(error))
        return
    select_after(slug, (None, numbers[0]))
    st.rerun()


def render_toolbar(
    slug: str,
    chosen: list[Row],
    edits: Edits,
    *,
    stale: bool,
    on_open: Callable[[Row], None],
    part: Part = Part.SUPPLY,
    folded: bool = False,
) -> None:
    """Сколько строк выбрано и действия с ними.

    Args:
        slug: Имя тендера.
        chosen: Выбранные строки в порядке перечня.
        edits: Сохранённые правки.
        stale: Правки относятся к прежней сборке: менять перечень пока нельзя.
        on_open: Показать окно строки.
        part: Открытая часть перечня: новая строка попадёт в неё.
        folded: Перечень укрупнённый: строку можно вынести из состава.
    """
    with st.container(
        horizontal=True,
        horizontal_alignment="distribute",
        vertical_alignment="center",
        key="toolbar",
    ):
        st.markdown(
            f"Выбрано строк: {len(chosen)}" if chosen else "Нажмите на строку, чтобы открыть её, или отметьте несколько",
            width="content",
        )
        with st.container(horizontal=True, width="content"):
            if len(chosen) == 1:
                st.button("Открыть", key="window-open", on_click=on_open, args=(chosen[0],))
            if chosen:
                if st.button("Вставить выше", key="insert-above", disabled=stale):
                    _insert_dialog(slug, chosen[0], True, part)
                if st.button("Вставить ниже", key="insert-below", disabled=stale):
                    _insert_dialog(slug, chosen[-1], False, part)
            elif st.button("Добавить строку", key="insert-end", disabled=stale):
                _insert_dialog(slug, None, False, part)
            if folded:
                _apart_button(slug, chosen, stale)
            st.button(
                "Удалить",
                key="danger-rows-delete",
                disabled=stale or not chosen,
                on_click=_delete,
                args=(slug, chosen),
            )
            action = None if stale else can_undo(slug, edits)
            st.button(
                "Отменить",
                key="undo-last",
                disabled=action is None,
                help=f"Отменить: {action}" if action else None,
                on_click=undo,
                args=(slug,),
            )


def render_form(slug: str, row: Row, table_no: int) -> None:
    """Форма правки выбранной строки: поля позиции и кнопки действий.

    Args:
        slug: Имя тендера, к которому относятся правки.
        row: Строка главного экрана, которую правят.
        table_no: Номер таблицы; входит в ключи виджетов, чтобы при смене
            отбора или перечня в форме остались значения новой строки.
    """
    row_id = _row_id(row, table_no)
    position = row.position

    _fields("edit", row_id, position, position.category)

    if position.qty_conflict:
        st.warning(
            CONFLICT_TEXT
            + "; ".join(f"{file}: {value}" for file, value in position.quantity_by_source.items())
        )

    with st.container(horizontal=True):
        st.button(
            "Сохранить",
            key=f"edit-save-{row_id}",
            type="primary",
            on_click=_save_row,
            args=(slug, row, table_no),
        )
        st.button(
            "Удалить",
            key=f"danger-delete-{row_id}",
            help="Вернёт кнопка «Отменить» над таблицей или экран «Полный перечень»",
            on_click=_delete,
            args=(slug, [row]),
        )
        if row.index is None:
            return
        st.button(
            "Проверено", key=f"edit-check-{row_id}", on_click=_check_row, args=(slug, row)
        )
        st.button(
            "Вернуть как было",
            key=f"edit-reset-{row_id}",
            type="tertiary",
            on_click=_reset_row,
            args=(slug, row),
        )
