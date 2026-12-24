"""Экран «Не вошло в перечень»: отклонённые строки, состав узлов, работы и машины."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import streamlit as st

from tender.assemble.store import read_json_list
from tender.edits import DELETED_REASON, open_edits, save_edits, set_row
from tender.edited_export import STALE_TEXT
from tender.extract.base import MachineItem, WorkItem
from tender.review import first_source, name_with_mark, source_place, unit_or_dash
from tender.schema import NodeDetail, Position, RejectedPosition
from tender.ui.rows import format_quantity
from tender.ui.state import set_error
from tender.workspace import work_dir

_REJECTED_FILE = "rejected.json"
_NODE_DETAILS_FILE = "node_details.json"
_WORKS_FILE = "works.json"
_MACHINES_FILE = "machines.json"
_DISMANTLED_FILE = "dismantled.json"
_EDITS_FILE = "edits.json"
_RESULT_FILE = "result.json"

# Заголовки колонок вкладок экрана.
_REJECTED_COLUMNS = ["Наименование", "Ед.", "Кол-во", "Причина", "Источник"]
_NODE_COLUMNS = ["Узел", "Число узлов", "Наименование", "Ед.", "Кол-во", "Источник"]
_WORK_COLUMNS = ["Работа", "Ед.", "Кол-во", "Раздел", "Файл"]
_MACHINE_COLUMNS = ["Машина", "Марка", "Кол-во", "Назначение", "Файл"]
_POSITION_COLUMNS = ["Наименование", "Ед.", "Кол-во", "Источник"]


def rejected_rows(wd: str | Path) -> list[tuple[str, int, RejectedPosition]]:
    """Строки, отброшенные файлом или удалённые правками пользователя.

    Возвращает тройки ``(kind, number, item)``: для файла — ``('file', номер,
    запись)``, для правки — ``('edit', index, запись)``. Удалённые строки
    добавляются только если правки не устарели.
    """
    work = Path(wd)
    rows: list[tuple[str, int, RejectedPosition]] = [
        ("file", number, item)
        for number, item in enumerate(read_json_list(work / _REJECTED_FILE, RejectedPosition))
    ]

    positions, edits, stale = open_edits(work)
    if not stale:
        by_index: dict[int, int] = {row.index: number for number, row in enumerate(edits.rows)}
        for row in edits.rows:
            if not row.deleted:
                continue
            number = by_index.get(row.index)
            if number is None or number >= len(positions):
                continue
            rows.append(
                (
                    "edit",
                    row.index,
                    RejectedPosition(
                        position=positions[row.index], reason=DELETED_REASON
                    ),
                )
            )
    return rows


def restore(slug: str, kind: str, number: int) -> None:
    """Вернуть отброшенную строку в перечень; ошибки показываются на экране.

    ``'edit'`` снимает признак удаления с правки, ``'file'`` добавляет копию
    позиции в ``edits.added``. После успешного возврата счётчик строк
    увеличивается, чтобы таблица пересоздалась без выбора.
    """
    try:
        work = work_dir(slug)
        positions, edits, stale = open_edits(work)
        if stale:
            raise ValueError(STALE_TEXT)

        if kind == "edit":
            if number < 0 or number >= len(positions):
                raise ValueError("строка уже не в перечне")
            edits = set_row(edits, number, positions[number], deleted=False)
        elif kind == "file":
            items = read_json_list(work / _REJECTED_FILE, RejectedPosition)
            if number < 0 or number >= len(items):
                raise ValueError("строка уже не отброшена")
            position = items[number].position.model_copy(deep=True)
            if any(item == position for item in edits.added):
                raise ValueError("строка уже возвращена в перечень")
            edits.added.append(position)
        else:
            raise ValueError("неизвестный источник отброшенной строки")

        save_edits(work / _EDITS_FILE, edits)
    except (ValueError, OSError) as error:
        set_error(error)
        return

    st.session_state["rejected-no"] = st.session_state.get("rejected-no", 0) + 1


def _position_rows(
    positions: list[Position],
) -> list[tuple[str, str, str, str]]:
    """Строки таблицы «Наименование», «Ед.», «Кол-во», «Источник»."""
    return [
        (name_with_mark(position), unit_or_dash(position), format_quantity(position.quantity), source_place(first_source(position)))
        for position in positions
    ]


def _rejected_table(
    rows: list[tuple[str, int, RejectedPosition]],
) -> list[tuple[str, str, str, str, str]]:
    """Строки таблицы отброшенных строк с причиной и источником."""
    return [
        (
            name_with_mark(item.position),
            unit_or_dash(item.position),
            format_quantity(item.position.quantity),
            item.reason,
            source_place(first_source(item.position)),
        )
        for _, _, item in rows
    ]


def _node_table(details: list[NodeDetail]) -> list[tuple[str, str, str, str, str, str]]:
    """Строки таблицы состава узлов."""
    return [
        (
            detail.node,
            format_quantity(detail.count),
            name_with_mark(detail.position),
            unit_or_dash(detail.position),
            format_quantity(detail.position.quantity),
            source_place(first_source(detail.position)),
        )
        for detail in details
    ]


def _work_table(works: list[WorkItem]) -> list[tuple[str, str, str, str, str]]:
    """Строки таблицы работ."""
    return [
        (
            work.name,
            work.unit or "",
            format_quantity(work.quantity),
            work.section or "",
            work.file or "",
        )
        for work in works
    ]


def _machine_table(machines: list[MachineItem]) -> list[tuple[str, str, str, str, str]]:
    """Строки таблицы машин."""
    return [
        (
            machine.name,
            machine.mark or "",
            format_quantity(machine.quantity),
            machine.purpose or "",
            machine.file or "",
        )
        for machine in machines
    ]


def _rejected_tab(slug: str, rows: list[tuple[str, int, RejectedPosition]]) -> None:
    """Вкладка «Отброшено»: таблица и возврат выбранной строки в перечень."""
    if not rows:
        st.info("Отброшенных строк нет.")
        return

    frame = pd.DataFrame(_rejected_table(rows), columns=_REJECTED_COLUMNS)
    selection = st.dataframe(
        frame,
        key=f"rejected-{st.session_state.get('rejected-no', 0)}",
        hide_index=True,
        on_select="rerun",
        selection_mode="single-row",
    )
    selected = selection.selection.rows
    if not selected:
        st.caption("Выберите строку, чтобы вернуть её в перечень.")
        return

    selected = [number for number in selection.selection.rows if number < len(rows)]
    if not selected:
        st.caption("Выберите строку, чтобы вернуть её в перечень.")
        return

    kind, number, _ = rows[selected[0]]
    st.button(
        "Вернуть в перечень",
        key="restore",
        on_click=restore,
        args=(slug, kind, number),
    )


def render(slug: str | None) -> None:
    """Экран «Не вошло в перечень» для выбранного тендера."""
    st.header("Не вошло в перечень")
    if not slug or not (work_dir(slug) / _RESULT_FILE).is_file():
        st.info("Перечня ещё нет: сначала обработайте тендер.")
        return

    work = work_dir(slug)
    if st.session_state.get("rejected-slug") not in (None, slug):
        st.session_state["rejected-no"] = st.session_state.get("rejected-no", 0) + 1
    st.session_state["rejected-slug"] = slug

    tab_rejected, tab_nodes, tab_works, tab_machines, tab_dismantled = st.tabs(
        ["Отброшено", "Состав узлов", "Работы", "Машины", "Демонтаж"]
    )

    with tab_rejected:
        _rejected_tab(slug, rejected_rows(work))

    with tab_nodes:
        details = read_json_list(work / _NODE_DETAILS_FILE, NodeDetail)
        if not details:
            st.info("Узлов нет.")
        else:
            st.dataframe(
                pd.DataFrame(_node_table(details), columns=_NODE_COLUMNS),
                hide_index=True,
            )

    with tab_works:
        works = read_json_list(work / _WORKS_FILE, WorkItem)
        if not works:
            st.info("Работ нет.")
        else:
            st.dataframe(
                pd.DataFrame(_work_table(works), columns=_WORK_COLUMNS),
                hide_index=True,
            )

    with tab_machines:
        machines = read_json_list(work / _MACHINES_FILE, MachineItem)
        if not machines:
            st.info("Машин нет.")
        else:
            st.dataframe(
                pd.DataFrame(_machine_table(machines), columns=_MACHINE_COLUMNS),
                hide_index=True,
            )

    with tab_dismantled:
        dismantled = read_json_list(work / _DISMANTLED_FILE, Position)
        if not dismantled:
            st.info("Демонтажа нет.")
        else:
            st.dataframe(
                pd.DataFrame(_position_rows(dismantled), columns=_POSITION_COLUMNS),
                hide_index=True,
            )
