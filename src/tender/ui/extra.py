"""Строки, не вошедшие в перечень: причины с объяснением, возврат и состав узлов."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
import streamlit as st

from tender.assemble.store import read_json_list
from tender.edits import DELETED_REASON, AddedPosition, Edits, delete_rows, open_edits
from tender.review import first_source, name_with_mark, source_place, unit_or_dash
from tender.schema import NodeDetail, Position, RejectedPosition
from tender.ui.edit_store import change_edits
from tender.ui.places import first_place, open_column, open_labels
from tender.ui.rows import format_quantity, in_file, matches
from tender.ui.style import count_text
from tender.workspace import work_dir

__all__ = [
    "GROUPS",
    "ReasonGroup",
    "RejectedRow",
    "nodes_tab",
    "reason_group",
    "rejected_rows",
    "restore",
    "show_restored",
]

_REJECTED_FILE = "rejected.json"

# Столбцы таблицы состава узлов.
_NODE_COLUMNS = ["Узел", "Документ", "Число узлов", "Наименование", "Ед.", "Кол-во", "Источник"]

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
    ReasonGroup(
        "Оборудование и материалы из смет",
        "Из сметы берутся только работы и машины. Поставка берётся из спецификаций, "
        "иначе она задвоится. Если нужной позиции в перечне нет, верните её кнопкой.",
        ("оборудование или материал из сметы: в перечень берётся из спецификаций",),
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


_BY_REASON = {reason: group for group in (*GROUPS, DELETED_GROUP) for reason in group.reasons}


def reason_group(reason: str) -> ReasonGroup:
    """Группа причины с объяснением; незнакомая причина получает свою группу."""
    return _BY_REASON.get(reason) or ReasonGroup(reason[:1].upper() + reason[1:], _OTHER_WHY, (reason,))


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
        dropped = sum(kind == "file" for kind, _, _ in rows)
        if 0 < dropped < len(rows):
            place = "отсеянные программой в конец перечня, удалённые вами на прежнее место"
        else:
            place = "в конец перечня" if dropped else "на прежнее место"
        st.session_state["restored-text"] = (
            f"Возвращено строк: {len(rows)}, {place}. Отменить можно кнопкой «Отменить»."
        )


def show_restored() -> None:
    """Один раз сказать, сколько строк вернули и куда они встали."""
    done = st.session_state.pop("restored-text", None)
    if done:
        st.toast(done, icon=":material/check:")


def _node_table(details: list[NodeDetail], labels: list[str]) -> list[tuple[str, ...]]:
    """Строки таблицы состава узлов; ``labels`` — надписи кнопок перехода к документу."""
    return [
        (
            detail.node,
            label,
            format_quantity(detail.count),
            name_with_mark(detail.position),
            unit_or_dash(detail.position),
            format_quantity(detail.position.quantity),
            source_place(first_source(detail.position)),
        )
        for detail, label in zip(details, labels)
    ]


def nodes_tab(slug: str, details: list[NodeDetail], text: str, file: str | None) -> None:
    """Состав узлов: детали, вместо которых в перечне стоит сам узел."""
    if not details:
        st.info("Узлов нет.")
        return
    shown = [
        detail
        for detail in details
        if in_file(detail.position, file)
        and matches(text, detail.node, name_with_mark(detail.position))
    ]
    if not shown:
        st.info("По этим условиям здесь ничего нет.")
        return
    places = [first_place(detail.position, name_with_mark(detail.position)) for detail in shown]
    st.dataframe(
        pd.DataFrame(_node_table(shown, open_labels(places)), columns=_NODE_COLUMNS),
        hide_index=True,
        key="nodes",
        column_config={"Документ": open_column(slug, "nodes-open", places)},
    )
