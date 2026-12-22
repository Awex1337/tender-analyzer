"""Экран «Опись»: ручная правка типов документов и участия в сверке.

Правки хранятся в ``<work>/inventory.overrides.json`` и применяются при
каждом разборе, поэтому исправление типа или признака участия сохраняется
и при повторной обработке тендера.
"""

from __future__ import annotations

from enum import Enum
from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st

from tender.config import work_dir
from tender.extract.run import is_supported
from tender.ingest.inventory import DocType, DocumentRecord, Inventory, load_inventory, save_inventory
from tender.ingest.overrides import (
    DocOverride,
    OVERRIDES_NAME,
    apply_overrides,
    load_overrides,
    save_overrides,
)
from tender.jobs.queue import submit
from tender.ui.state import go, set_error

# Имя файла описи в рабочем каталоге тендера.
_INVENTORY_NAME = "inventory.json"

# Имя файла ручных правок в рабочем каталоге тендера.
_OVERRIDES_NAME = OVERRIDES_NAME

# Колонки таблицы описи; правятся только «Тип» и «Участвует».
_COLUMNS = ["Файл", "Тип", "Участвует", "Дубль", "Скан", "Предупреждения"]

# Колонки, которые редактор запрещает менять.
_READONLY = ["Файл", "Дубль", "Скан", "Предупреждения"]

# Ключ счёта версий таблицы: каждое сохранение меняет ключ виджета.
_VERSION_KEY = "inventory-no"


class _Label(str, Enum):
    """Служебный тип-обёртка; не используется, только для полноты аннотаций."""


# Русские названия типов документов пакета тендера.
TYPE_LABELS: dict[DocType, str] = {
    DocType.VOR: "Ведомость объёмов работ",
    DocType.TECH_PART: "Техническая часть, ТЗ",
    DocType.SPEC_DRAWING: "Спецификация, чертёж",
    DocType.QUESTIONNAIRE: "Опросный лист, задание заводу",
    DocType.ESTIMATE: "Смета",
    DocType.PNR_PROGRAM: "Программа ПНР",
    DocType.PROCUREMENT: "Закупочная документация",
    DocType.PROJECT_SECTION: "Раздел проекта",
    DocType.REFERENCE: "Справочный документ",
    DocType.ANSWER_BOOK: "Книга расчёта",
    DocType.ARCHIVE: "Архив",
    DocType.UNKNOWN: "Не определён",
}

# Название типа по его значению; неизвестное значение даёт «Не определён».
_LABEL_BY_NAME: dict[str, str] = {label.value: label for label in TYPE_LABELS.values()}

# Название типа по его значению; неизвестное значение даёт «Не определён».
_NAME_BY_LABEL: dict[str, str] = {label: name for name, label in _LABEL_BY_NAME.items()}


def _label(doc_type: DocType) -> str:
    """Русское название типа документа."""
    return TYPE_LABELS.get(doc_type, TYPE_LABELS[DocType.UNKNOWN])


def _doc_type(label: str) -> DocType:
    """Тип документа по русскому названию; неизвестное — ``UNKNOWN``."""
    name = _NAME_BY_LABEL.get(label)
    return DocType(name) if name is not None else DocType.UNKNOWN


def _scan_text(record: DocumentRecord) -> str:
    """Признак сканирования: «весь» либо номера сканированных страниц."""
    if record.has_text_layer is False:
        return "весь"
    return ", ".join(str(page) for page in record.scan_pages)


def changed_overrides(
    inv: Inventory,
    rows: list[tuple[str, DocType, bool]],
    old: dict[str, DocOverride],
) -> dict[str, DocOverride]:
    """Правки по строкам таблицы; аргумент ``old`` не изменяется.

    Для каждой строки сравниваются тип и признак участия с записью описи.
    Если значение в таблице совпадает с описью, правка для него снимается
    (``None``), иначе берётся из прежней правки. Строка попадает в результат,
    если хотя бы одна из двух правок не пуста.

    Args:
        inv: Опись пакета тендера.
        rows: Тройки «путь, тип, участвует» из таблицы.
        old: Прежние правки.

    Returns:
        Новый словарь правок.
    """
    by_path = {record.path: record for record in inv.documents}
    result: dict[str, DocOverride] = dict(old)

    for path, doc_type, relevant in rows:
        record = by_path.get(path)
        if record is None:
            continue

        previous = old.get(path)
        new_type = doc_type if doc_type != record.doc_type else (
            previous.doc_type if previous is not None else None
        )
        new_relevant = relevant if relevant != record.relevant else (
            previous.relevant if previous is not None else None
        )

        if new_type is None and new_relevant is None:
            result.pop(path, None)
        else:
            result[path] = DocOverride(doc_type=new_type, relevant=new_relevant)

    return result


def _save(slug: str, rows: list[tuple[str, DocType, bool]], again: bool) -> None:
    """Сохранить правки описи и, при ``again``, поставить обработку заново.

    Args:
        slug: Слаг тендера.
        rows: Тройки «путь, тип, участвует» из таблицы.
        again: Поставить тендер в очередь после сохранения.
    """
    try:
        wd = work_dir(slug)
        inv = load_inventory(wd / _INVENTORY_NAME)
        overrides = changed_overrides(
            inv, rows, load_overrides(wd / _OVERRIDES_NAME)
        )
        save_overrides(wd / _OVERRIDES_NAME, overrides)
        save_inventory(apply_overrides(inv, overrides), wd / _INVENTORY_NAME)
        st.session_state[_VERSION_KEY] = st.session_state.get(_VERSION_KEY, 0) + 1
    except (ValueError, OSError) as error:
        set_error(error)
        return

    if again:
        submit(slug)
        go("Ход обработки", slug)


def _frame(inv: Inventory) -> pd.DataFrame:
    """Таблица описи для ``st.data_editor``."""
    return pd.DataFrame(
        [
            {
                "Файл": record.path,
                "Тип": _label(record.doc_type),
                "Участвует": record.relevant,
                "Дубль": record.duplicate_of or "",
                "Скан": _scan_text(record),
                "Предупреждения": "; ".join(record.warnings),
            }
            for record in inv.documents
        ],
        columns=_COLUMNS,
    )


def _rows(frame: pd.DataFrame) -> list[tuple[str, DocType, bool]]:
    """Тройки «путь, тип, участвует» из отредактированной таблицы."""
    result: list[tuple[str, DocType, bool]] = []
    for row in frame.to_dict("records"):
        path = str(row["Файл"])
        result.append((path, _doc_type(str(row["Тип"])), bool(row["Участвует"])))
    return result


def _warn_unsupported(inv: Inventory, rows: list[tuple[str, DocType, bool]]) -> None:
    """Предупредить о типах, которые программа с таким расширением не разбирает."""
    by_path = {record.path: record for record in inv.documents}
    for path, doc_type, relevant in rows:
        if not relevant:
            continue
        record = by_path.get(path)
        if record is None or is_supported(doc_type, record.ext):
            continue
        st.warning(f"{path}: этот тип с расширением {record.ext} программа не разбирает")


def render(slug: str | None) -> None:
    """Показать опись тендера с возможностью правки типов и участия."""
    st.header("Опись")
    if not slug:
        st.info("Описи ещё нет: сначала обработайте тендер.")
        return

    path = work_dir(slug) / _INVENTORY_NAME
    if not path.is_file():
        st.info("Описи ещё нет: сначала обработайте тендер.")
        return

    try:
        inv = load_inventory(path)
    except (ValueError, OSError) as error:
        set_error(error)
        st.info("Описи ещё нет: сначала обработайте тендер.")
        return

    no = st.session_state.setdefault(_VERSION_KEY, 0)
    edited = st.data_editor(
        _frame(inv),
        key=f"inventory-{no}",
        hide_index=True,
        disabled=_READONLY,
        column_config={
            "Тип": st.column_config.SelectboxColumn(
                options=list(TYPE_LABELS.values()), required=True
            )
        },
    )
    rows = _rows(edited)
    _warn_unsupported(inv, rows)

    st.button(
        "Сохранить",
        key="inventory-save",
        on_click=_save,
        args=(slug, rows, False),
    )
    st.button(
        "Сохранить и обработать заново",
        key="inventory-rerun",
        on_click=_save,
        args=(slug, rows, True),
    )
</file>
