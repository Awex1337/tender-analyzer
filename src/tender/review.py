"""Правила отбора позиций, которые нужно проверить вручную.

Модуль используется и выгрузкой в Excel, и будущим экраном проверки, поэтому
общие признаки спорности собраны здесь в одном месте.
"""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Any

from tender.schema import Category, Position, SourceRef
from tender.work_words import JobKind, name_kind

__all__ = [
    "NO_UNIT",
    "CUSTOMER_NOTE",
    "IGNORED_CHECK_FLAGS",
    "CONFIDENCE_LIMIT",
    "FLAG_TEXTS",
    "QTY_CONFLICT_TEXT",
    "NO_QUANTITY_TEXT",
    "job_kind",
    "name_with_mark",
    "unit_or_dash",
    "note_text",
    "site_text",
    "first_source",
    "sheet_page",
    "source_files",
    "source_place",
    "quantity_variants",
    "check_reasons",
    "needs_check",
]

# Пустая единица измерения показывается длинным тире.
NO_UNIT = "—"
# У тендера несколько объектов, а к какому относится строка, документы не говорят.
NO_SITE = "не ясен"
CUSTOMER_NOTE = "оборудование Заказчика"

# Флаги, которые не считаются признаком необходимости ручной проверки.
IGNORED_CHECK_FLAGS = frozenset({"summed"})

# Порог уверенности, ниже которого позиция попадает на лист «Проверка».
CONFIDENCE_LIMIT = 0.6

# Русские пояснения к флагам и расхождению количеств.
FLAG_TEXTS: dict[str, str] = {
    "node_multiplied": "количество умножено на число узлов",
    "node_metal": "масса узла по чертежу",
    "unit_default": "единица подставлена",
    "category_llm": "категория от модели",
    "units_differ": "в документах разные единицы",
    "pdf_unit_conflict": "проверьте единицу количества на границе частей таблицы PDF",
    "ocr": "прочитано со скана",
    "not_in_supply": "возможно, не входит в поставку",
    "other_sheets": "есть на других листах ВОР",
    "drawing_hold": "зарегистрировано расхождение с книгой",
    "qty_mixed": "в ячейке несколько количеств",
    "qty_unverified": "количество модели не подтверждено текстом ячейки",
    "qty_unallocated": "общий итог другого документа не распределён по строкам",
    "work_volume": "из ведомости объёмов работ",
    "load_table": "из таблицы нагрузок",
    "existing_scheme": "со схемы действующей установки",
    "product_parts": "входит в состав шкафа или терминала",
    "requirements_only": "из таблицы требований, количества в ней нет",
    "maybe_repeat": "возможно, повтор",
    "estimate_supply": "из сметы",
    "kind_llm": "вид строки от модели",
}
QTY_CONFLICT_TEXT = "количества в документах расходятся"
NO_QUANTITY_TEXT = "количество не указано"


def job_kind(position: Position) -> str:
    """Вид работы или машины; у строки, которую добавил пользователь, — по её названию."""
    if position.category is Category.MACHINE:
        return JobKind.MACHINE.value
    kinds = {kind.value for kind in JobKind if kind is not JobKind.MACHINE}
    if position.group in kinds:
        return position.group
    return (name_kind(position.name) or JobKind.BUILD).value


def name_with_mark(position: Position) -> str:
    """Наименование с маркой; марка не дублируется, если уже есть в наименовании."""
    name = position.name.strip()
    mark = (position.mark or "").strip()
    if not mark or mark.lower() in name.lower():
        return name
    return f"{name} {mark}".strip()


def unit_or_dash(position: Position) -> str:
    """Единица измерения или длинное тире, если она не определена."""
    return position.unit or position.unit_raw or NO_UNIT


def note_text(position: Position) -> str:
    """Примечание позиции; для оборудования Заказчика добавляется его пометка."""
    parts = [position.note.strip()] if position.note and position.note.strip() else []
    if position.customer_supplied:
        parts.append(CUSTOMER_NOTE)
    return "; ".join(parts)


def site_text(position: Position) -> str:
    """Объект строки; пишется, только когда объектов в тендере несколько."""
    return position.site or NO_SITE


def first_source(position: Position) -> Any:
    """Первый источник позиции или ``None``, если источников нет."""
    return position.sources[0] if position.sources else None


def sheet_page(source: Any) -> str:
    """«Лист / страница» источника: лист, страница или оба значения."""
    if source is None:
        return ""
    sheet = source.sheet or ""
    page = source.page
    if sheet and page:
        return f"{sheet} / стр. {page}"
    return str(sheet or page or "")


def source_files(position: Position) -> str:
    """Имя файла, из которого взята строка, и сколько ещё файлов её содержат."""
    files = list(dict.fromkeys(source.file for source in position.sources))
    if not files:
        return ""
    name = PurePosixPath(files[0]).name
    return name if len(files) == 1 else f"{name} (+{len(files) - 1})"


def source_place(source: SourceRef | None) -> str:
    """Человекочитаемое место источника: файл, лист, страница, таблица, строка.

    Для ``None`` возвращается пустая строка. Номер строки называется «абзац»,
    если источник — обычный текст Word (без листа, страницы и таблицы), и
    «строка» во всех остальных случаях.
    """
    if source is None:
        return ""
    parts: list[str] = [source.file]
    if source.sheet:
        parts.append(f"лист «{source.sheet}»")
    if source.page is not None:
        parts.append(f"стр. {source.page}")
    if source.table is not None:
        parts.append(f"таблица {source.table}")
    if source.row is not None:
        if source.table is None and source.page is None and not source.sheet:
            parts.append(f"абзац {source.row}")
        else:
            parts.append(f"строка {source.row}")
    return ", ".join(parts)


def quantity_variants(position: Position) -> str:
    """Количества по источникам в виде ``файл: значение``."""
    return "; ".join(f"{file}: {value}" for file, value in position.quantity_by_source.items())


def check_reasons(position: Position) -> list[str]:
    """Перечень причин попасть на лист «Проверка» для позиции."""
    reasons: list[str] = []
    if position.confidence is not None and position.confidence < CONFIDENCE_LIMIT:
        reasons.append(f"уверенность {position.confidence:.2f}")
    if position.qty_conflict:
        reasons.append(QTY_CONFLICT_TEXT)
    if position.quantity is None:
        reasons.append(NO_QUANTITY_TEXT)
    for flag in position.flags:
        if flag in IGNORED_CHECK_FLAGS:
            continue
        reasons.append(FLAG_TEXTS.get(flag, flag))
    return reasons


def needs_check(position: Position) -> bool:
    """Позиция требует ручной проверки: слабая уверенность, спор или значимый флаг."""
    if check_reasons(position):
        return True
    return any(flag not in IGNORED_CHECK_FLAGS for flag in position.flags)
