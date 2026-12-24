"""Вкладка «Не разобрано»: строки таблиц, которые программа видит, но не прочитала."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from tender.leftovers import LeftItem, LeftView, gap_place
from tender.ui.style import muted

__all__ = ["TAB_LEFT", "render_left"]

TAB_LEFT = "Не разобрано"

_INTRO = (
    "В этих строках таблиц есть количество, но прочитать их программа не смогла. "
    "В перечень и в полноту они не входят. Сверьте с документом и, если позиция нужна, "
    "впишите её на экране «Перечень»."
)
_OLD_TEXT = "Тендер обработан прежней версией программы. Обработайте его заново, и список появится."
_EMPTY_TEXT = "Всё разобрано: каждая строка с количеством в перечне или в «Не вошло»."

_ROW_COLUMNS = ["Строка документа", "Почему", "Где"]
_SHEET_COLUMNS = ["Где", "Таблица", "Почему", "Строк"]
_GAP_COLUMNS = ["Где", "Нет номеров", "После", "Перед"]


def _rows(items: list[LeftItem], key: str) -> None:
    """Таблица строк документа."""
    st.dataframe(
        pd.DataFrame(
            [(item.row.text, item.row.reason, "; ".join(item.places)) for item in items],
            columns=_ROW_COLUMNS,
        ),
        hide_index=True,
        key=key,
        column_config={"Строка документа": st.column_config.TextColumn(width="large")},
    )


def render_left(view: LeftView | None) -> None:
    """Показать неразобранное: сначала то, что проверить, остальное свёрнуто."""
    if view is None:
        st.info(_OLD_TEXT)
        return
    if view.empty:
        st.info(_EMPTY_TEXT)
        return
    st.write(_INTRO)

    st.markdown(f"**Проверить: {len(view.check)}**")
    if view.check:
        _rows(view.check, "left-check")
    else:
        muted("Строк, похожих на поставку, не осталось.")

    if view.sheets:
        st.markdown(f"**Таблицы, которые программа не прочла: {len(view.sheets)}**")
        st.dataframe(
            pd.DataFrame(
                [(s.place, s.title, s.reason, str(s.rows or "")) for s in view.sheets],
                columns=_SHEET_COLUMNS,
            ),
            hide_index=True,
            key="left-sheets",
        )
    if view.gaps:
        st.markdown(f"**Пропуски в нумерации: {len(view.gaps)}**")
        st.dataframe(
            pd.DataFrame(
                [(gap_place(g), ", ".join(g.missing), g.after, g.before) for g in view.gaps],
                columns=_GAP_COLUMNS,
            ),
            hide_index=True,
            key="left-gaps",
        )
    if view.known:
        with st.expander(f"Прочитаны в другом месте документов: {len(view.known)}"):
            _rows(view.known, "left-known")
    if view.other:
        with st.expander(f"Похоже, не поставка (работы, демонтаж, машины): {len(view.other)}"):
            _rows(view.other, "left-other")
