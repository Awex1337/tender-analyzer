"""Экран «Не вошло в перечень»: отклонённые строки, состав узлов, работы и машины."""

from __future__ import annotations

import html
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
import streamlit as st

from tender.assemble.store import read_json_list
from tender.edits import DELETED_REASON, AddedPosition, Edits, delete_rows, open_edits
from tender.extract.base import MachineItem, WorkItem
from tender.leftovers import view_leftovers
from tender.review import first_source, name_with_mark, source_place, unit_or_dash
from tender.schema import NodeDetail, Position, RejectedPosition
from tender.ui.edit_store import change_edits
from tender.ui.left_tab import TAB_LEFT, render_left
from tender.ui.rows import format_quantity
from tender.ui.style import count_text, muted, page_title
from tender.workspace import work_dir

_REJECTED_FILE = "rejected.json"
_NODE_DETAILS_FILE = "node_details.json"
_WORKS_FILE = "works.json"
_MACHINES_FILE = "machines.json"
_DISMANTLED_FILE = "dismantled.json"
_RESULT_FILE = "result.json"

# Заголовки колонок вкладок экрана.
_NODE_COLUMNS = ["Узел", "Число узлов", "Наименование", "Ед.", "Кол-во", "Источник"]
_WORK_COLUMNS = ["Работа", "Ед.", "Кол-во", "Раздел", "Файл"]
_MACHINE_COLUMNS = ["Машина", "Марка", "Кол-во", "Назначение", "Файл"]
_POSITION_COLUMNS = ["Наименование", "Ед.", "Кол-во", "Источник"]


_INTRO = (
    "Эти строки программа нашла в документах, но не посчитала оборудованием или материалом "
    "к поставке. Если она ошиблась, верните строку, и она появится в перечне."
)

# Сколько строк группы показывать сразу и добавлять по кнопке «Показать ещё».
_PAGE = 20

# Ширина столбцов группы: наименование, количество, источник, «Вернуть».
_WIDTHS = [4, 1.2, 3, 1]

# Откуда строка: из rejected.json, удалённая из перечня, удалённая добавленная.
RejectedRow = tuple[str, int, RejectedPosition]


@dataclass(frozen=True, slots=True)
class ReasonGroup:
    """Причины с одним объяснением для пользователя."""

    title: str
    why: str
    reasons: tuple[str, ...]


GROUPS: tuple[ReasonGroup, ...] = (
    ReasonGroup(
        "Заголовки и итоги таблиц",
        "Это подписи внутри таблицы, поставлять по ним нечего.",
        ("заголовок раздела", "строка-группа", "итоговая строка"),
    ),
    ReasonGroup(
        "Заголовки узлов",
        "Это название узла. В перечень вошли материалы, из которых он состоит.",
        ("заголовок узла",),
    ),
    ReasonGroup(
        "Уже установлено",
        "В документе указано, что оборудование существующее.",
        ("существующее оборудование",),
    ),
    ReasonGroup(
        "Оставлено место",
        "В документе указано, что под это оборудование только зарезервировано место.",
        ("место под оборудование",),
    ),
    ReasonGroup(
        "Входит в состав изделия",
        "Это части шкафа или терминала, они поставляются вместе с ним.",
        ("состав изделия",),
    ),
    ReasonGroup("Работы", "Строка описывает работу, а не поставку.", ("работа",)),
    ReasonGroup(
        "Ведомости объёмов работ",
        "Таблица перечисляет объёмы работ. Материалы к поставке берутся из спецификаций.",
        ("ведомость объёмов работ",),
    ),
    ReasonGroup(
        "Машины и механизмы",
        "Это техника подрядчика для работ, её не поставляют.",
        ("машины и механизмы",),
    ),
    ReasonGroup("Отходы", "Это мусор и отходы от работ, их вывозят.", ("отходы",)),
    ReasonGroup(
        "Таблицы нагрузок",
        "Таблица показывает мощность потребителей, а не поставку.",
        ("таблица нагрузок",),
    ),
    ReasonGroup(
        "Без количества",
        "Оборудование упомянуто в тексте или в требованиях, но сколько его нужно, не указано.",
        ("в тексте без количества", "таблица требований без количества"),
    ),
    ReasonGroup(
        "Примечания и обозначения",
        "Это примечание к таблице или пояснение к чертежу.",
        ("примечание", "легенда чертежа"),
    ),
    ReasonGroup(
        "Нормативы и документы",
        "Это ссылка на стандарт или документ, а не изделие.",
        ("норматив или документ",),
    ),
    ReasonGroup(
        "Слипшиеся строки",
        "Несколько строк таблицы прочитались как одна. Сверьте их с документом.",
        ("слипшиеся строки таблицы",),
    ),
)
DELETED_GROUP = ReasonGroup("Удалено вами", "Эти строки вы удалили из перечня.", (DELETED_REASON,))
_OTHER_WHY = "Программа не посчитала эти строки поставкой."


def rejected_rows(wd: str | Path) -> list[RejectedRow]:
    """Строки, отброшенные программой или удалённые пользователем.

    Возвращает тройки ``(вид, номер, запись)``: ``file`` — номер в
    ``rejected.json``, ``edit`` — номер строки собранного перечня, ``added`` —
    номер добавленной строки в правках. Возвращённые в перечень не показываются.
    Правки к прежней сборке не учитываются.
    """
    work = Path(wd)
    items = read_json_list(work / _REJECTED_FILE, RejectedPosition)
    positions, edits, stale = open_edits(work)
    if stale:
        edits = Edits(base=edits.base)

    # У возвращённых прежними версиями программы исходная позиция не записана.
    returned = Counter(
        (item.origin or item.plain()).model_dump_json() for item in edits.added
    )
    rows: list[RejectedRow] = []
    for number, item in enumerate(items):
        key = item.position.model_dump_json()
        if returned[key]:
            returned[key] -= 1
        else:
            rows.append(("file", number, item))
    rows.extend(
        ("edit", row.index, RejectedPosition(position=positions[row.index], reason=DELETED_REASON))
        for row in edits.rows
        if row.deleted and row.index < len(positions)
    )
    rows.extend(
        ("added", number, RejectedPosition(position=item.plain(), reason=DELETED_REASON))
        for number, item in enumerate(edits.added)
        if item.deleted
    )
    return rows


def group_rows(rows: list[RejectedRow]) -> list[tuple[ReasonGroup, list[RejectedRow]]]:
    """Непустые группы по порядку; незнакомая причина получает свою группу."""
    known = {reason: group for group in (*GROUPS, DELETED_GROUP) for reason in group.reasons}
    found: dict[ReasonGroup, list[RejectedRow]] = {}
    for row in rows:
        reason = row[2].reason
        group = known.get(reason) or ReasonGroup(
            reason[:1].upper() + reason[1:], _OTHER_WHY, (reason,)
        )
        found.setdefault(group, []).append(row)
    order = {group: number for number, group in enumerate(GROUPS)}
    order[DELETED_GROUP] = len(order) + 1
    return sorted(found.items(), key=lambda item: order.get(item[0], len(GROUPS)))


def restore(slug: str, rows: list[RejectedRow]) -> None:
    """Вернуть строки в перечень одним действием; ошибки показываются на экране.

    Удалённые встают на прежнее место, отброшенные программой — в конец перечня.
    """

    def change(positions: list[Position], edits: Edits) -> Edits:
        # Экран мог устареть: строку уже вернули в другой вкладке или перечень пересобрали.
        current = rejected_rows(work_dir(slug))
        if any(row not in current for row in rows):
            raise ValueError("Список изменился: часть строк уже возвращена")
        result = delete_rows(
            edits,
            positions,
            [number for kind, number, _ in rows if kind == "edit"],
            [number for kind, number, _ in rows if kind == "added"],
            deleted=False,
        )
        result.added.extend(
            AddedPosition.of(item.position, origin=item.position)
            for kind, _, item in rows
            if kind == "file"
        )
        return result

    number = count_text(len(rows), "строки", "строк", "строк")
    if change_edits(slug, f"возврат {number}", change):
        place = "в конец перечня" if rows[0][0] == "file" else "на прежнее место"
        st.session_state["restored-text"] = (
            f"Возвращено строк: {len(rows)}, {place}. "
            "Отменить можно кнопкой «Отменить» на экране «Перечень»."
        )


def _position_rows(
    positions: list[Position],
) -> list[tuple[str, str, str, str]]:
    """Строки таблицы «Наименование», «Ед.», «Кол-во», «Источник»."""
    return [
        (name_with_mark(position), unit_or_dash(position), format_quantity(position.quantity), source_place(first_source(position)))
        for position in positions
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


def _amount(position: Position) -> str:
    """Количество с единицей; без количества — пусто."""
    if position.quantity is None:
        return ""
    unit = position.unit or position.unit_raw or ""
    return f"{format_quantity(position.quantity)} {unit}".strip()


def _show_more(key: str) -> None:
    st.session_state[key] = st.session_state.get(key, _PAGE) + _PAGE


def _group(slug: str, number: int, group: ReasonGroup, rows: list[RejectedRow]) -> None:
    """Карточка причины: число строк, объяснение и строки с кнопкой возврата."""
    limit_key = f"rejected-limit-{slug}-{group.title}"
    limit = st.session_state.get(limit_key, _PAGE)
    with st.container(border=True, key=f"table-group-{number}"):
        with st.container(
            horizontal=True,
            horizontal_alignment="distribute",
            vertical_alignment="center",
            key=f"head-group-{number}",
        ):
            st.html(
                f'<div class="ta-name">{html.escape(group.title)}: {len(rows)}</div>'
                f'<div class="ta-muted">{html.escape(group.why)}</div>',
                width="content",
            )
            st.button(
                "Вернуть все",
                key=f"restore-group-{number}",
                on_click=restore,
                args=(slug, rows),
            )
        for row in rows[:limit]:
            kind, item_no, item = row
            position = item.position
            with st.container(key=f"row-rejected-{kind}-{item_no}"):
                name, amount, place, button = st.columns(_WIDTHS, vertical_alignment="center")
                name.html(f'<div class="ta-file">{html.escape(name_with_mark(position))}</div>')
                amount.html(f'<div class="ta-amount">{html.escape(_amount(position))}</div>')
                source = html.escape(source_place(first_source(position)))
                place.html(f'<div class="ta-muted ta-file">{source}</div>')
                button.button(
                    "Вернуть",
                    key=f"link-restore-{kind}-{item_no}",
                    type="tertiary",
                    on_click=restore,
                    args=(slug, [row]),
                )
        if len(rows) > limit:
            st.button(
                f"Показать ещё, осталось {len(rows) - limit}",
                key=f"rejected-more-{number}",
                type="tertiary",
                on_click=_show_more,
                args=(limit_key,),
            )


def _rejected_tab(slug: str, rows: list[RejectedRow]) -> None:
    """Вкладка «Отброшено»: строки по причинам, возврат одной или всей группы."""
    text = st.session_state.pop("restored-text", None)
    if text:
        st.success(text)
    if not rows:
        st.info("Отброшенных строк нет.")
        return
    for number, (group, items) in enumerate(group_rows(rows)):
        _group(slug, number, group, items)


def render(slug: str | None) -> None:
    """Экран «Не вошло в перечень» для выбранного тендера."""
    page_title("Не вошло в перечень", "rejected")
    if not slug or not (work_dir(slug) / _RESULT_FILE).is_file():
        st.info("Перечня ещё нет: сначала обработайте тендер.")
        return

    st.write(_INTRO)
    work = work_dir(slug)
    _, edits, stale = open_edits(work)
    if stale and (edits.rows or edits.added):
        muted("Правки ещё не перенесены на новую сборку. Сделайте это на экране «Перечень».")
    tab_rejected, tab_left, tab_nodes, tab_works, tab_machines, tab_dismantled = st.tabs(
        ["Отброшено", TAB_LEFT, "Состав узлов", "Работы", "Машины", "Демонтаж"],
        default=TAB_LEFT if st.session_state.pop("open-left", False) else None,
    )

    with tab_rejected:
        _rejected_tab(slug, rejected_rows(work))

    with tab_left:
        render_left(view_leftovers(work))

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
