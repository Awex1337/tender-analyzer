"""Поиск спецификаций внутри PDF: на каких страницах документа они лежат.

Имя файла и первые страницы раздела проекта часто не говорят, что внутри есть
спецификация. Поэтому таблицы ищутся на всех страницах, а отличить спецификацию от
похожих таблиц (машины, отходы, штат) помогают форма шапки и подпись.
"""

from __future__ import annotations

import re
from pathlib import Path

import pdfplumber

from tender.pdf.clean import compact, layout_from_pdf_page, rotated_words
from tender.pdf.layout import PageLayout, fix_mojibake
from tender.pdf.row_split import has_quantity
from tender.pdf.table import RawTable, find_tables
from tender.schema import EXISTING_SCHEME, LOAD_TABLE, PRODUCT_PARTS, WORK_VOLUME, Flag

__all__ = [
    "ForeignTables",
    "find_spec_pages",
    "is_continued",
    "is_foreign_title",
    "is_spec_table",
    "is_supply_like",
    "may_have_spec",
    "page_may_have_spec",
]

#: Слова шапки, без которых таблица не разбирается: «наименование» и «количество».
_HEADER_STEMS = ("наимен", "кол")

#: Подпись или название листа, по которым таблица — перечень поставки.
_SPEC_CAPTION_RE = re.compile(
    r"спецификаци"
    r"|ведомост\w*\s+(?:\w+\s+){0,2}?(?:материал|издели|элемент|конструкци|оборудовани|покрыти|стал)"
)

#: Прямое название спецификации: слова вроде «машинный зал» рядом с ним — место, а не вид таблицы.
_SPEC_NAME_STEM = "спецификаци"

#: Спецификация того, что не поставляется: машины и оснастка строителей.
_FOREIGN_SPEC_RE = re.compile(
    r"спецификаци\w*\s+(?:\w+\s+)?(?:машин|механизмов|оснастки|инструмент\w*|транспортных средств)(?!\w)"
)

#: Подпись или название листа похожих таблиц, которые поставкой не являются.
_OTHER_CAPTION_RE = re.compile(
    r"потребност|машин|механизм|транспорт|инструмент|отход|выброс|загрязн|веществ"
    r"|персонал|работающ|экспликаци|строповк|оснастк|грузопод[ъь]?[её]м|об[ъь]?[её]м\w*\s+(?:\w+\s+){0,3}?работ"
)

#: Компактные куски шапки, которых в спецификации не бывает.
_OTHER_HEADER_STEMS = (
    "назначени", "областьприменени", "мощност", "грузопод", "наименованиегруз", "массагруз",
    "отход", "опасност", "професси", "должност", "загрязн",
)

#: Те из них, что говорят об отходах, выбросах и штате. Остальные бывают и у «Перечня оборудования».
_WASTE_HEADER_STEMS = ("отход", "опасност", "загрязн", "професси", "должност")

#: Количество не в штуках поставки: «т/год», «чел.», «в смену».
_OTHER_QTY_RE = re.compile(r"год|чел|смен|сут")

#: Шапка «Наименование и техническая характеристика» бывает только в спецификации оборудования.
_EQUIPMENT_NAME_STEM = "техническ"

#: Подпись ведомости объёмов работ.
_WORK_VOLUME_RE = re.compile(r"ведомост\w*\s+об[ъь]?[её]м\w*\s+(?:\w+\s+){0,3}?работ")

#: Слова подписи, при которых в таблице есть и поставка: такую ведомость отбрасывать нельзя.
_SUPPLY_CAPTION_RE = re.compile(r"материал|оборудовани|издели|спецификаци")

#: Слова подписи таблиц не о поставке: демонтаж и технико-экономические показатели.
_DEMOUNT_STEM = "демонт"
_FIGURES_STEM = "показател"

#: Подпись «Комплектация <шкаф, терминал или шифр изделия>»: изделие приходит собранным.
_PRODUCT_PARTS_RE = re.compile(
    r"комплектаци\w*\s+(?:(?:шкаф|ячейк|терминал|панел|щит)\w*|[а-яёa-z]{2,}[\s-]?\d)"
)

#: Подпись продолжения: «Продолжение таблицы 3», «Окончание таблицы 3».
_CONTINUED_RE = re.compile(r"(?:продолжение|окончание)\s+таблиц")

#: Графа названия в таблице нагрузок: «Наименование потребителя».
_LOAD_NAME_STEM = "потребител"

#: Название листа со схемой действующей установки; ищется в правом нижнем углу, где штамп.
_EXISTING_TITLE = ("нормальная", "схема")
_STAMP_LEFT_SHARE = 0.5
_STAMP_TOP_SHARE = 0.7


def may_have_spec(text: str) -> bool:
    """True, когда на странице есть слова шапки спецификации.

    Быстрая проверка по тексту: разметка листа строится только для таких страниц.

    Args:
        text: Текст страницы, в том числе с кракозябрами cp1251.
    """
    value = compact(fix_mojibake(text))
    return all(stem in value for stem in _HEADER_STEMS)


def page_may_have_spec(page: pdfplumber.page.Page, text: str) -> bool:
    """То же для страницы: графа «Кол.» бывает подписана вертикально и в ``text`` не видна.

    Args:
        page: Страница pdfplumber.
        text: Её обычный текст.
    """
    if may_have_spec(text):
        return True
    if _HEADER_STEMS[0] not in compact(fix_mojibake(text)):
        return False
    return may_have_spec(" ".join([text, *(word.text for word in rotated_words(page))]))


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


def _is_other(text: str) -> bool:
    """True, когда название говорит о посторонней таблице: машины, отходы, штат."""
    if _FOREIGN_SPEC_RE.search(text):
        return True
    return _SPEC_NAME_STEM not in text and bool(_OTHER_CAPTION_RE.search(text))


def is_foreign_title(title: str) -> bool:
    """True, когда подпись говорит, что таблица не о поставке: работы, демонтаж, машины, площади."""
    text = title.lower()
    if _DEMOUNT_STEM in text:
        return True
    return not _SUPPLY_CAPTION_RE.search(text) and (_is_other(text) or _FIGURES_STEM in text)


def is_spec_table(table: RawTable) -> bool:
    """True, когда таблица — спецификация или ведомость материалов.

    Форма шапки говорит сама за себя, если кроме названия и количества есть масса и
    позиция (обозначение) либо графа «Наименование и техническая характеристика».
    Прочим таблицам нужна подпись «Спецификация …» или «Ведомость материалов …».
    Под прямой подписью «Спецификация …» достаточно графы «Поз.».
    Машины, отходы, штат и объёмы работ отсеиваются по подписи и шапке. Название листа
    решает, только если своя подпись таблицы ничего не говорит.

    Args:
        table: Таблица листа с ролями колонок.
    """
    roles = table.roles
    if "name" not in roles or "qty" not in roles:
        return False

    caption, sheet_title = table.caption.lower(), (table.sheet_title or "").lower()
    named = _SPEC_NAME_STEM in caption
    header = "".join(compact(cell) for cell in table.header)
    if _is_other(caption) or (not _SPEC_CAPTION_RE.search(caption) and _is_other(sheet_title)):
        return False
    if any(stem in header for stem in _OTHER_HEADER_STEMS):
        return False
    if _OTHER_QTY_RE.search(_header(table, "qty")):
        return False

    by_form = "mass" in roles and ("mark" in roles or "pos" in roles)
    by_form = by_form or ("unit" in roles and _EQUIPMENT_NAME_STEM in _header(table, "name"))
    by_caption = bool(_SPEC_CAPTION_RE.search(f"{caption} {sheet_title}")) and bool(
        {"unit", "mass", "mark"} & set(roles)
    )
    by_caption = by_caption or (named and "pos" in roles)
    return (by_form or by_caption) and _has_data(table)


def is_supply_like(table: RawTable) -> bool:
    """True, когда таблица с количеством может оказаться поставкой, хотя спецификацией не названа.

    Проверка мягче, чем :func:`is_spec_table`: «Перечень оборудования» в разделе охраны
    окружающей среды сама программа не прочтёт, но сказать о нём человеку нужно.

    Args:
        table: Таблица листа с ролями колонок.
    """
    if "name" not in table.roles or "qty" not in table.roles:
        return False
    header = "".join(compact(cell) for cell in table.header)
    foreign = (
        _is_other(table.caption.lower())
        or any(stem in header for stem in _WASTE_HEADER_STEMS)
        or _OTHER_QTY_RE.search(_header(table, "qty"))
    )
    return not foreign and _has_data(table)


def _is_operating_scheme(layout: PageLayout | None) -> bool:
    """True для листа «Нормальная схема …»: на нём то, что уже стоит и работает."""
    if layout is None:
        return False
    words = [
        word
        for word in (*layout.words, *layout.stamp_words)
        if word.x0 >= layout.width * _STAMP_LEFT_SHARE and word.top >= layout.height * _STAMP_TOP_SHARE
    ]
    first, second = _EXISTING_TITLE
    return any(
        left.text.lower() == first
        and right.text.lower() == second
        and right.x0 >= left.x1 - 1
        and abs(left.top - right.top) < left.bottom - left.top
        for left in words
        for right in words
    )


def is_continued(table: RawTable, header: list[str], page: int) -> bool:
    """True, когда это продолжение таблицы с предыдущей страницы: шапка та же, подписи нет.

    Args:
        table: Таблица листа.
        header: Шапка предыдущей таблицы документа в компактной форме.
        page: Страница предыдущей таблицы.
    """
    caption = table.caption.lower()
    titled = any(char.isalpha() for char in caption) and not _CONTINUED_RE.search(caption)
    return not titled and table.page == page + 1 and [compact(cell) for cell in table.header] == header


class ForeignTables:
    """Узнаёт таблицы документа, которые поставкой не являются, хотя шапка у них похожая.

    Ведомость объёмов работ занимает несколько страниц, а подписана только на первой,
    поэтому таблица с той же шапкой и без своей подписи считается продолжением.
    Экземпляр нужен один на документ, таблицы передаются по порядку.
    """

    def __init__(self) -> None:
        self._header: list[str] = []
        self._page = 0
        self._flag: Flag | None = None

    def flag(self, table: RawTable, layout: PageLayout | None) -> Flag | None:
        """Признак посторонней таблицы или ``None``.

        Args:
            table: Таблица листа.
            layout: Разметка листа; ``None`` для таблиц из Markdown.
        """
        header = [compact(cell) for cell in table.header]
        flag = self._own_flag(table, layout)
        if flag is None and is_continued(table, self._header, self._page):
            flag = self._flag
        self._header, self._page, self._flag = header, table.page, flag
        return flag

    def _own_flag(self, table: RawTable, layout: PageLayout | None) -> Flag | None:
        """Признак по самой таблице: подпись, графа названия, название листа."""
        caption = table.caption.lower()
        if _WORK_VOLUME_RE.search(caption) and not _SUPPLY_CAPTION_RE.search(caption):
            return WORK_VOLUME
        if _PRODUCT_PARTS_RE.search(caption):
            return PRODUCT_PARTS
        if _LOAD_NAME_STEM in _header(table, "name"):
            return LOAD_TABLE
        return EXISTING_SCHEME if _is_operating_scheme(layout) else None


def find_spec_pages(
    path: Path,
    pages: list[int],
    warnings: list[str] | None = None,
    unsure: list[int] | None = None,
) -> list[int]:
    """Номера страниц, на которых есть спецификация.

    Args:
        path: Путь к файлу PDF.
        pages: Страницы, которые стоит проверить (см. :func:`may_have_spec`), с 1.
        warnings: Список, куда добавляются листы, на которых разбор таблиц не удался.
        unsure: Список, куда добавляются страницы без спецификации, где есть таблица,
            похожая на поставку (:func:`is_supply_like`).

    Returns:
        Номера страниц по возрастанию.
    """
    if not pages:
        return []
    found: list[int] = []
    with pdfplumber.open(path) as pdf:
        for number in sorted(pages):
            page = pdf.pages[number - 1]
            try:
                tables = find_tables(layout_from_pdf_page(page, number))
            except Exception as error:  # noqa: BLE001 - ошибка одного листа не роняет документ
                tables = []
                if warnings is not None:
                    warnings.append(
                        f"стр. {number} — таблицы не разобраны, проверьте лист вручную: {error}"
                    )
            if any(is_spec_table(table) for table in tables):
                found.append(number)
            elif unsure is not None and any(is_supply_like(table) for table in tables):
                unsure.append(number)
            # Разметка листа большая: без очистки память растёт с каждой страницей.
            page.close()
    return found
