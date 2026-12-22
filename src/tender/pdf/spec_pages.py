"""Поиск спецификаций внутри PDF: на каких страницах документа они лежат.

Имя файла и первые страницы раздела проекта часто не говорят, что внутри есть
спецификация. Поэтому таблицы ищутся на всех страницах, а отличить спецификацию от
похожих таблиц (машины, отходы, штат) помогают форма шапки и подпись.
"""

from __future__ import annotations

import re
from pathlib import Path

import pdfplumber

from tender.pdf.clean import compact, layout_from_pdf_page
from tender.pdf.layout import fix_mojibake
from tender.pdf.row_split import has_quantity
from tender.pdf.table import RawTable, find_tables

__all__ = ["find_spec_pages", "is_spec_table", "may_have_spec"]

#: Слова шапки, без которых таблица не разбирается: «наименование» и «количество».
_HEADER_STEMS = ("наимен", "кол")

#: Подпись или название листа, по которым таблица — перечень поставки.
_SPEC_CAPTION_RE = re.compile(
    r"спецификаци"
    r"|ведомост\w*\s+(?:\w+\s+){0,2}?(?:материал|издели|элемент|конструкци|оборудовани|покрыти|стал)"
)

#: Подпись или название листа похожих таблиц, которые поставкой не являются.
_OTHER_CAPTION_RE = re.compile(
    r"потребност|машин|механизм|транспорт|инструмент|отход|выброс|загрязн|веществ"
    r"|персонал|работающ|экспликаци|об[ъь]?[её]м\w*\s+(?:\w+\s+){0,3}?работ"
)

#: Компактные куски шапки, которых в спецификации не бывает.
_OTHER_HEADER_STEMS = (
    "назначени", "областьприменени", "мощност", "грузопод", "отход", "опасност", "професси", "должност", "загрязн",
)

#: Количество не в штуках поставки: «т/год», «чел.», «в смену».
_OTHER_QTY_RE = re.compile(r"год|чел|смен|сут")

#: Шапка «Наименование и техническая характеристика» бывает только в спецификации оборудования.
_EQUIPMENT_NAME_STEM = "техническ"


def may_have_spec(text: str) -> bool:
    """True, когда на странице есть слова шапки спецификации.

    Быстрая проверка по тексту: разметка листа строится только для таких страниц.

    Args:
        text: Текст страницы, в том числе с кракозябрами cp1251.
    """
    value = compact(fix_mojibake(text))
    return all(stem in value for stem in _HEADER_STEMS)


def _header(table: RawTable, role: str) -> str:
    """Компактная форма ячейки шапки по роли; без роли — пустая строка."""
    index = table.roles.get(role)
    if index is None or not 0 <= index < len(table.header):
        return ""
    return compact(table.header[index])


def _has_data(table: RawTable) -> bool:
    """True, когда хотя бы в одной строке есть и название, и количество."""
    name, qty = table.roles["name"], table.roles["qty"]
    return any(
        len(row) > max(name, qty)
        and any(char.isalpha() for char in row[name])
        and has_quantity(row[qty])
        for row in table.rows
    )


def is_spec_table(table: RawTable) -> bool:
    """True, когда таблица — спецификация или ведомость материалов.

    Форма шапки говорит сама за себя, если кроме названия и количества есть масса и
    позиция (обозначение) либо графа «Наименование и техническая характеристика».
    Прочим таблицам нужна подпись «Спецификация …» или «Ведомость материалов …».
    Машины, отходы, штат и объёмы работ отсеиваются по подписи и шапке.

    Args:
        table: Таблица листа с ролями колонок.
    """
    roles = table.roles
    if "name" not in roles or "qty" not in roles:
        return False

    title = f"{table.caption} {table.sheet_title}".lower()
    header = "".join(compact(cell) for cell in table.header)
    if _OTHER_CAPTION_RE.search(title) or any(stem in header for stem in _OTHER_HEADER_STEMS):
        return False
    if _OTHER_QTY_RE.search(_header(table, "qty")):
        return False

    by_form = "mass" in roles and ("mark" in roles or "pos" in roles)
    by_form = by_form or ("unit" in roles and _EQUIPMENT_NAME_STEM in _header(table, "name"))
    by_caption = bool(_SPEC_CAPTION_RE.search(title)) and bool({"unit", "mass", "mark"} & set(roles))
    return (by_form or by_caption) and _has_data(table)


def find_spec_pages(path: Path, pages: list[int]) -> list[int]:
    """Номера страниц, на которых есть спецификация.

    Args:
        path: Путь к файлу PDF.
        pages: Страницы, которые стоит проверить (см. :func:`may_have_spec`), с 1.

    Returns:
        Номера страниц по возрастанию.
    """
    if not pages:
        return []
    found: list[int] = []
    with pdfplumber.open(path) as pdf:
        for number in sorted(pages):
            page = pdf.pages[number - 1]
            if any(is_spec_table(table) for table in find_tables(layout_from_pdf_page(page, number))):
                found.append(number)
            # Разметка листа большая: без очистки память растёт с каждой страницей.
            page.close()
    return found
