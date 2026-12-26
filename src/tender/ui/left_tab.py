"""Вкладка «Не разобрано» полного перечня: строки таблиц, которые программа видит, но не прочитала."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from tender.leftovers import LeftItem, LeftView, gap_place
from tender.schema import SourceRef
from tender.ui.places import Place, open_column, open_labels
from tender.ui.rows import matches
from tender.ui.style import muted

__all__ = ["TAB_LEFT", "left_files", "render_left"]

TAB_LEFT = "Не разобрано"

_INTRO = (
    "В этих строках таблиц есть количество, но прочитать их программа не смогла. "
    "В перечень и в полноту они не входят. Сверьте с документом и, если позиция нужна, "
    "впишите её на экране «Перечень»."
)
_OLD_TEXT = "Тендер обработан прежней версией программы. Обработайте его заново, и список появится."
_EMPTY_TEXT = "Всё разобрано: каждая строка с количеством в перечне или среди отсеянных."

_OPEN = "Документ"
_ROW_COLUMNS = ["Строка документа", "Почему", "Где"]
_SHEET_COLUMNS = ["Где", "Таблица", "Почему", "Строк"]
_GAP_COLUMNS = ["Где", "Нет номеров", "После", "Перед"]


def _table(slug: str, key: str, frame: pd.DataFrame, places: list[Place], **config: object) -> None:
    """Таблица, у каждой строки которой есть кнопка перехода к документу."""
    frame.insert(1, _OPEN, open_labels(places))
    st.dataframe(
        frame,
        hide_index=True,
        key=key,
        column_config={_OPEN: open_column(slug, f"{key}-open", places), **config},
    )


def _rows(slug: str, items: list[LeftItem], key: str) -> None:
    """Таблица строк документа."""
    _table(
        slug,
        key,
        pd.DataFrame(
            [(item.row.text, item.row.reason, "; ".join(item.places)) for item in items],
            columns=_ROW_COLUMNS,
        ),
        [Place(item.sources[0], item.row.text) for item in items],
        **{"Строка документа": st.column_config.TextColumn(width=460)},
    )


def _filtered(view: LeftView, text: str, file: str | None) -> LeftView:
    """Неразобранное, подходящее под поиск и файл."""

    def items(rows: list[LeftItem]) -> list[LeftItem]:
        return [
            item
            for item in rows
            if matches(text, item.row.text)
            and (file is None or any(source.file == file for source in item.sources))
        ]

    return LeftView(
        check=items(view.check),
        known=items(view.known),
        other=items(view.other),
        sheets=[s for s in view.sheets if file in (None, s.source.file) and matches(text, s.title, s.reason)],
        gaps=[
            g
            for g in view.gaps
            if file in (None, g.file) and matches(text, *g.missing, g.after, g.before)
        ],
    )


def left_files(view: LeftView | None) -> set[str]:
    """Файлы, в которых осталось неразобранное."""
    if view is None:
        return set()
    items = [*view.check, *view.known, *view.other]
    return (
        {source.file for item in items for source in item.sources}
        | {sheet.source.file for sheet in view.sheets}
        | {gap.file for gap in view.gaps}
    )


def render_left(slug: str, view: LeftView | None, text: str = "", file: str | None = None) -> None:
    """Показать неразобранное: сначала то, что проверить, остальное свёрнуто.

    Args:
        slug: Имя тендера.
        view: Неразобранное; ``None``, если тендер обработан до появления учёта.
        text: Запрос из поля поиска.
        file: Отбор по файлу; ``None`` — любой.
    """
    if view is None:
        st.info(_OLD_TEXT)
        return
    if view.empty:
        st.info(_EMPTY_TEXT)
        return
    view = _filtered(view, text, file)
    if view.empty:
        st.info("По этим условиям здесь ничего нет.")
        return
    st.write(_INTRO)

    st.markdown(f"**Проверить: {len(view.check)}**")
    if view.check:
        _rows(slug, view.check, "left-check")
    else:
        muted("Строк, похожих на поставку, не осталось.")

    if view.sheets:
        st.markdown(f"**Таблицы, которые программа не прочла: {len(view.sheets)}**")
        _table(
            slug,
            "left-sheets",
            pd.DataFrame(
                [(s.place, s.title, s.reason, str(s.rows or "")) for s in view.sheets],
                columns=_SHEET_COLUMNS,
            ),
            [Place(s.source, s.title or s.reason) for s in view.sheets],
        )
    if view.gaps:
        st.markdown(f"**Пропуски в нумерации: {len(view.gaps)}**")
        _table(
            slug,
            "left-gaps",
            pd.DataFrame(
                [(gap_place(g), ", ".join(g.missing), g.after, g.before) for g in view.gaps],
                columns=_GAP_COLUMNS,
            ),
            [
                Place(
                    SourceRef(file=g.file, page=g.page, table=g.table),
                    f"Нет номеров: {', '.join(g.missing)}",
                )
                for g in view.gaps
            ],
        )
    if view.known:
        with st.expander(f"Прочитаны в другом месте документов: {len(view.known)}"):
            _rows(slug, view.known, "left-known")
    if view.other:
        with st.expander(f"Похоже, не поставка (работы, демонтаж, машины): {len(view.other)}"):
            _rows(slug, view.other, "left-other")
