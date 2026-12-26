"""Разбор таблиц Word-документов пакета тендера на позиции.

Модуль работает только на ``python-docx`` и регулярных выражениях: никаких
обращений к LLM и к сети. Абзацы документа в этой фазе не разбираются —
обрабатываются только таблицы, найденные в теле документа.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, TypeVar

from docx import Document
from docx.table import Table, _Row
from docx.text.paragraph import Paragraph
from rapidfuzz import fuzz
from pydantic import BaseModel, Field

from tender.extract.base import ExtractResult, LeftRow, Leftovers, MachineItem, WorkItem, job_unit, snippet
from tender.extract.left_rows import (
    LOST_ROW,
    UNREAD_TABLE,
    WITH_WORK,
    distinct_cells,
    left_row,
    lost_in_table,
)
from tender.extract.branches import BranchReader, Line, set_branches
from tender.extract.numbering import label_of
from tender.extract.size_rows import add_title_mark, full_name, size_titles, with_title_cells
from tender.extract.vor_formula import U, fix_unit
from tender.ingest.inventory import DocumentRecord
from tender.normalize import norm_text
from tender.pdf.quantity_rows import is_quantity_row
from tender.schema import REQUIREMENTS_ONLY, Category, Position, SourceRef
from tender.sites import names_site

if TYPE_CHECKING:  # pragma: no cover - только для подсказок типов
    from tender.llm.client import LLMClient

__all__ = ["extract"]

_SiteRow = TypeVar("_SiteRow", Position, WorkItem, MachineItem)

# Ключевые слова ролей колонок: это стемы, чтобы подходили любые словоформы.
# Порядок проверки закреплён в ``_ROLE_ORDER`` и здесь не важен.
_DEMOLISH_KEYWORDS = ("демонтир",)
_NAME_KEYWORDS = ("наименован", "вид оборудован", "тип устанавлива")
_UNIT_KEYWORDS = ("ед изм", "единиц")
_QTY_KEYWORDS = ("кол-во", "кол во", "количеств", "кол")
_NOTE_KEYWORDS = ("примечан",)
_MARK_KEYWORDS = ("марк", "обозначен", "тип")
_PARAMS_KEYWORDS = ("характеристик", "основные параметр", "тип оборудован")

# Колонки таблицы машин и механизмов: «область применения» и «назначение».
_PURPOSE_KEYWORDS = ("област", "назначен")

# Слова-начала наименования работы: такая строка — работа, а не позиция.
_WORK_WORDS_RE = re.compile(
    r"(?:монтаж|демонтаж|укладка|засыпка|разработка|прокладка(?!\s+[а-яё-]+ая(?![а-яё])))(?![а-яё])|(?:де)?монтажные\s+работы"
)

# Короткие ключевые слова: ищутся только как отдельные слова простой формы
# заголовка, никогда как подстрока и никогда в сжатой форме.
_SHORT_KEYWORDS = frozenset({"кол", "тип"})

# Ключевые слова, при наличии которых «тип» ролью марки не считается.
_MARK_EXCLUDES = ("тип устанавлива", "тип демонтир", "тип сигнал", "тип оборудован")

# Максимальная длина сжатой заголовка «ед…», который считается единицей измерения.
_UNIT_COMPRESSED_LIMIT = 8

# Ключевые слова таблицы требований.
_REQUIREMENT_KEYWORDS = ("требуемое значение", "наименование параметра")

# Заголовок таблицы требований: роль колонок не определяется.
_REQUIREMENT_ROLES: dict[str, int] = {}

# Графы таблицы требований: название параметра и его значение.
_PARAMETER_KEYWORDS = ("наименование параметра",)
_VALUE_KEYWORDS = ("требуемое значение",)

# Порог схожести наименования позиции и заголовка таблицы требований.
_REQUIREMENT_MIN_SCORE = 80.0

# Максимальная длина ``section`` позиции.
_SECTION_LIMIT = 200

# Строка, состоящая только из цифр и разделителей (нумерация строк).
_ONLY_DIGITS_RE = re.compile(r"[\d\s.,]+")

# Нумерация строки таблицы: только цифры, точки и пробелы («2.», «2.2»).
_NUMERIC_CELL_RE = re.compile(r"[\d.\s]+")

# Количество в одной строке ячейки: число, за которым идёт остаток текста.
# Внутри числа допустимы только пробел и неразрывный пробел: перенос строки
# separates два разных количества и склеивать их в одно нельзя.
_QTY_RE = re.compile(r"\s*(\d[\d \xa0]*(?:[.,]\d+)?)\s*(.*)$", re.S)

# Число в начале строки ячейки: «123 м» или «118 шт. на стеллажах».
_LINE_QTY_RE = re.compile(r"^\s*(\d[\d \xa0]*(?:[.,]\d+)?)")

# Общий префикс наименования: строка, оканчивающаяся на двоеточие.
_COMMON_PREFIX_RE = re.compile(r"[:：]\s*$")

# Маркер списка в строке наименования: «- Кабель ВВГнг 3х2,5».
_LIST_MARKER_RE = re.compile(r"^[-–—*]\s*")

# Единица измерения в начале остатка после числа.
_UNIT_RE = re.compile(r"(" + U + r"|компл\w*|элемент\w*)\.?")

# Символы, обрезаемые по краям наименования и остатка.
_TRIM_CHARS = " ,;:-–—"
_NOTE_TRIM_CHARS = " .,;"

# Пунктуация: в простой форме заголовка превращается в пробелы.
_PUNCT_RE = re.compile(r"[^\w\s]", re.UNICODE)

# Всё, кроме букв и цифр: сжатая форма заголовка и ключевого слова.
_NON_ALNUM_RE = re.compile(r"[^\w]", re.UNICODE)

# Разделители слов: пробелы и дефисы (в простой форме заголовка).
_WORD_SPLIT_RE = re.compile(r"[\s-]+")

# Заглавные буквы (кириллица и латиница) в значении колонки параметров.
_UPPER_RE = re.compile(r"[А-ЯЁA-Z]")


# Максимальная длина значения, которое считается обозначением продукции.
_DESIGNATION_LIMIT = 60

# Роль колонки: ``dismantle`` — демонтируемое, ``name`` — наименование и так далее.
_Role = str

# Стиль заголовка: «Heading 1», «Заголовок 2».
_HEADING_STYLE_RE = re.compile(r"(?:heading|заголовок)\s*(\d)", re.IGNORECASE)

# Порядок проверки ролей: одна колонка получает ровно одну роль.
_ROLE_ORDER: tuple[str, ...] = (
    "dismantle",
    "name",
    "unit",
    "qty",
    "note",
    "mark",
    "params",
    "purpose",
)


class _Table(BaseModel):
    """Таблица документа, подготовленная к разбору."""

    number: int
    heading: str | None = None
    #: Ближайший заголовок документа над таблицей, где назван объект: «3 ПС 110 кВ Луговая».
    chapter: str | None = None
    rows: list[list[str]] = Field(default_factory=list)
    roles: dict[str, int] = Field(default_factory=dict)
    is_requirement: bool = False
    #: Графа изделия в таблице с параметрами, где каждая строка — своё изделие.
    product_index: int | None = None
    #: Графы работ, когда таблица начинается с объекта: «Объект | Перечень работ | Ед. | Кол-во».
    job_roles: dict[str, int] = Field(default_factory=dict)
    #: Графы материалов в такой таблице.
    supply_roles: dict[str, int] = Field(default_factory=dict)
    #: Строки, в которых ячейка работы объединена с ячейкой выше.
    merged_jobs: set[int] = Field(default_factory=set)
    #: 1-based номер первой строки данных внутри ``table.rows`` документа.
    first_row_index: int = 1


def _tag_name(element: object) -> str:
    """Имя элемента XML без пространства имён."""
    tag = getattr(element, "tag", "")
    return tag.rpartition("}")[2]


def _has_digit(text: str) -> bool:
    """Есть ли в тексте хотя бы одна цифра."""
    return any(char.isdigit() for char in text)


def _header_forms(cell: str) -> tuple[str, str]:
    """Две формы заголовка колонки: простая и сжатая.

    Простая форма: ``norm_text`` (нижний регистр, ``ё`` -> ``е``), пунктуация
    заменяется пробелами и повторы пробелов сворачиваются — «Ед.изм.» даёт
    «ед изм», «Кол-во» даёт «кол во». Сжатая форма: только буквы и цифры без
    пробелов — «Ед. изм.» даёт «едизм». Ключевые слова сравниваются в обеих
    формах, поэтому написание заголовка роли не мешает.
    """
    spaced = " ".join(_PUNCT_RE.sub(" ", norm_text(cell)).split())
    return spaced, _NON_ALNUM_RE.sub("", norm_text(cell))


def _match_role(header: str, keywords: tuple[str, ...]) -> bool:
    """Есть ли в заголовке колонки одно из ключевых слов-стемов.

    Ключевое слово считается найденным, если оно является подстрокой простой
    формы заголовка либо его сжатой формы. Короткие слова (``_SHORT_KEYWORDS``)
    ищутся только как отдельные слова простой формы.
    """
    spaced, compressed = _header_forms(header)
    for keyword in keywords:
        if keyword in _SHORT_KEYWORDS:
            if keyword in _WORD_SPLIT_RE.split(spaced):
                return True
            continue
        if keyword in spaced or _NON_ALNUM_RE.sub("", keyword) in compressed:
            return True
    return False


def _is_unit_header(header: str) -> bool:
    """Колонка единиц измерения: ключевое слово или короткий заголовок на «ед»."""
    if _match_role(header, _UNIT_KEYWORDS):
        return True
    _, compressed = _header_forms(header)
    return compressed.startswith("ед") and len(compressed) <= _UNIT_COMPRESSED_LIMIT


def _is_qty_header(header: str) -> bool:
    """Колонка количества: ключевое слово или отдельное слово «кол»."""
    return _match_role(header, _QTY_KEYWORDS)


def _is_mark_header(header: str) -> bool:
    """Колонка марки: «марка», «обозначение» или «тип» как отдельное слово.

    «Тип» не даёт роль марки, если речь о типе устанавливаемого, демонтируемого,
    сигнального или оборудования: такие колонки разбираются как наименование,
    демонтируемое или параметры.
    """
    if _match_role(header, _MARK_EXCLUDES):
        return False
    return _match_role(header, _MARK_KEYWORDS)


def _assign_roles(header: list[str]) -> dict[str, int]:
    """Назначить каждой роли первую подошедшую колонку: ``{роль: индекс колонки}``.

    Порядок проверки закреплён: демонтируемое, наименование, единица, количество,
    примечание, марка, параметры. Одна колонка получает ровно одну роль, а
    соседние колонки со склеенной ячейкой (одинаковая подпись) роль не получают.
    """
    roles: dict[str, int] = {}
    claimed: set[int] = set()

    for index, cell in enumerate(header):
        if index in claimed:
            continue
        # Склеенная ячейка заголовка повторяет подпись в соседних колонках.
        claimed.update(
            other for other, value in enumerate(header) if other != index and value == cell
        )

        # Колонка демонтируемого получает только эту роль и никогда не становится
        # количеством или наименованием.
        if _match_role(cell, _DEMOLISH_KEYWORDS):
            roles.setdefault("dismantle", index)
            continue

        for role in _ROLE_ORDER:
            if role in roles:
                continue
            if _role_matches(role, cell):
                roles[role] = index
                break

    return roles


def _role_matches(role: str, header: str) -> bool:
    """Подошла ли колонка роли ``role`` по её заголовку."""
    if role == "unit":
        return _is_unit_header(header)
    if role == "qty":
        return _is_qty_header(header)
    if role == "mark":
        return _is_mark_header(header)
    if role == "purpose":
        return _is_purpose_header(header)
    return _match_role(header, _ROLE_KEYWORDS[role])


def _is_purpose_header(header: str) -> bool:
    """Колонка назначения: «область применения» или «назначение».

    «Область» считается ролью назначения только вместе со стемом «применен»,
    иначе колонка «область поставки» принималась бы за назначение машины.
    """
    if _match_role(header, ("назначен",)):
        return True
    return _match_role(header, ("област",)) and _match_role(header, ("применен",))


#: Графа с названиями работ и графа с материалами для них.
_JOB_COLUMN_RE = re.compile(r"(?:перечень|наименование|вид|виды|состав|описание)\s+(?:[а-я-]+\s+){0,2}работ(?![а-я])")
_SUPPLY_COLUMN_RE = re.compile(r"(?:материал|оборудовани)[а-я]*")


def _own_amount(header: list[str], column: int) -> dict[str, int]:
    """Графы единицы и количества сразу справа от названия; без количества — пусто."""
    roles = {"name": column}
    for index in range(column + 1, len(header)):
        if header[index] == header[column]:  # объединённая ячейка шапки
            continue
        if _is_unit_header(header[index]) and "unit" not in roles:
            roles["unit"] = index
        elif _is_qty_header(header[index]):
            return {**roles, "qty": index}
        else:
            break
    return {}


def _job_columns(header: list[str], roles: dict[str, int]) -> tuple[dict[str, int], dict[str, int]]:
    """Графы работ и материалов таблицы, первая графа которой называет объект.

    В таблице «Наименование объекта | Перечень работ | Ед. | Кол-во | Материалы | Ед. | Кол-во»
    название объекта общее на все строки, а сами работы стоят в своей графе.
    """
    if "name" not in roles:
        return {}, {}
    texts = [norm_text(cell) for cell in header]
    named = texts[roles["name"]]
    if _JOB_COLUMN_RE.search(named) or _SUPPLY_COLUMN_RE.search(named):
        return {}, {}
    jobs: dict[str, int] = {}
    supply: dict[str, int] = {}
    for index, text in enumerate(texts):
        if index <= roles["name"] or text == named:
            continue
        if not jobs and _JOB_COLUMN_RE.search(text):
            jobs = _own_amount(header, index)
        elif jobs and not supply and _SUPPLY_COLUMN_RE.search(text):
            supply = _own_amount(header, index)
    return jobs, supply


def _merged_above(table: Table, column: int, start: int) -> set[int]:
    """Номера строк данных, где ячейка графы — продолжение ячейки предыдущей строки."""
    cells = [row.cells[column]._tc if column < len(row.cells) else None for row in table.rows]
    return {
        index - start
        for index in range(start + 1, len(cells))
        if cells[index] is not None and cells[index] is cells[index - 1]
    }


def _is_requirement_header(header: list[str]) -> bool:
    """Таблица требований: в заголовке есть «требуемое значение» или «наименование параметра»."""
    return _match_role(" ".join(header), _REQUIREMENT_KEYWORDS)


def _product_column(header: list[str]) -> int | None:
    """Графа изделия таблицы требований или ``None``.

    Таблица «Наименование продукции | Наименование параметра | Требуемое значение»
    перечисляет изделия, а таблица без графы изделия описывает одно изделие из заголовка.
    """
    if not all(_match_role(" ".join(header), keys) for keys in (_PARAMETER_KEYWORDS, _VALUE_KEYWORDS)):
        return None
    return next(
        (
            index
            for index, cell in enumerate(header)
            if _match_role(cell, _NAME_KEYWORDS) and not _match_role(cell, _PARAMETER_KEYWORDS)
        ),
        None,
    )


# Ключевые слова ролей, проверяемых по общему правилу ``_match_role``.
_ROLE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "dismantle": _DEMOLISH_KEYWORDS,
    "name": _NAME_KEYWORDS,
    "note": _NOTE_KEYWORDS,
    "params": _PARAMS_KEYWORDS,
}


def _glue_header(row0: list[str], row1: list[str]) -> list[str] | None:
    """Склеенный заголовок или ``None``, если вторая строка заголовком не является.

    Строка не склеивается, если содержит цифры (нумерация колонок или строка
    данных) либо в ней меньше двух различных непустых значений (одиночный
    подзаголовок или пустая строка).
    """
    values = [cell for cell in row1 if cell]
    if _has_digit(" ".join(row1)) or len(set(values)) < 2:
        return None

    merged: list[str] = []
    for index, cell in enumerate(row0):
        extra = row1[index] if index < len(row1) else ""
        merged.append(f"{cell} {extra}".strip() if extra and extra != cell else cell)
    return merged


def _row_spans(row: _Row) -> list[tuple[int, int]]:
    """Пары ``(начальная grid-колонка, ширина)`` физических ячеек строки.

    Отсчёт колонок ведётся от ``row.grid_cols_before``: строка может начинаться
    с пропущенных колонок.
    """
    spans: list[tuple[int, int]] = []
    start = row.grid_cols_before
    for tc in row._tr.tc_lst:
        width = tc.grid_span
        spans.append((start, width))
        start += width
    return spans


def _aligned_rows(table: Table) -> list[list[str]]:
    """Строки таблицы, выровненные по сетке первой строки.

    В реальных таблицах Word сетка слитых ячеек меняется внутри таблицы:
    ``row.cells`` повторяет слитую ячейку по разу на каждую grid-колонку, и
    из-за этого логические колонки строк смещаются. Если у строки столько же
    физических ячеек, сколько у первой строки (и больше одной), но раскладка
    другая, текст k-й физической ячейки раскладывается по всем grid-колонкам
    k-й ячейки первой строки. Во всех остальных случаях строка остаётся как есть.
    """
    raw_rows: list[list[str]] = [
        [_normalize_cell(cell.text) for cell in row.cells] for row in table.rows
    ]
    if not raw_rows:
        return raw_rows

    reference = _row_spans(table.rows[0])
    aligned: list[list[str]] = []

    for row, cells in zip(table.rows, raw_rows):
        spans = _row_spans(row)
        if len(spans) == len(reference) and len(spans) > 1 and spans != reference:
            before = row.grid_cols_before
            rebuilt: list[str] = []
            for (cell_start, _), (_, ref_width) in zip(spans, reference):
                index = cell_start - before
                text = cells[index] if 0 <= index < len(cells) else ""
                rebuilt.extend([text] * ref_width)
            aligned.append(rebuilt)
        else:
            aligned.append(cells)

    return aligned


def _read_table(number: int, table: Table, heading: str | None) -> _Table:
    """Прочитать таблицу: заголовок (со склейкой строк) и роли колонок.

    Переводы строк ячеек сохраняются: многострочные количества и наименования
    сопоставляются построчно, а в одну строку текст схлопывается уже при
    использовании (:func:`_flatten`).
    """
    rows = _aligned_rows(table)
    if not rows:
        return _Table(number=number, heading=heading)

    header = rows[0]
    data_start = 1
    if len(rows) > 1:
        merged = _glue_header(header, rows[1])
        if merged is not None:
            header = merged
            data_start = 2

    is_requirement = _is_requirement_header(header)
    product_index = _product_column(header) if is_requirement else None
    if product_index is not None and any(_is_qty_header(cell) for cell in header):
        # Изделия с количеством — обычная спецификация, хотя в ней есть и параметры.
        is_requirement = False
    roles = _REQUIREMENT_ROLES if is_requirement else _assign_roles(header)
    if product_index is not None and not is_requirement:
        roles["name"] = product_index
    jobs, supply = ({}, {}) if is_requirement else _job_columns(header, roles)
    return _Table(
        number=number,
        heading=heading,
        rows=rows[data_start:],
        roles=roles,
        is_requirement=is_requirement,
        product_index=product_index,
        job_roles=jobs,
        supply_roles=supply,
        merged_jobs=_merged_above(table, jobs["name"], data_start) if jobs else set(),
        first_row_index=data_start + 1,
    )


def _is_group_row(cells: list[str], name_index: int | None) -> bool:
    """Строка-группа: все непустые ячейки одинаковы либо заполнена только колонка наименования.

    Нумерация строк слева от колонки наименования («1», «2.», «2.2») при решении
    игнорируется. Если кроме нумерации заполнено только наименование, строка
    считается группой лишь тогда, когда из него читается категория («Оборудование»,
    «Материалы»): «2.2 | Лента» позицией остаётся.
    """
    values = [cell for cell in cells if cell]
    if not values:
        return False
    if name_index is None:
        return len(set(values)) == 1

    # Нумерация строк слева от колонки наименования при решении игнорируется.
    numbered = [
        cell
        for index, cell in enumerate(cells)
        if cell and not (index < name_index and _NUMERIC_CELL_RE.fullmatch(cell))
    ]
    if not numbered:
        return False

    # Числовая ячейка в строке не встречалась: действует прежнее правило.
    if len(numbered) == len(values):
        return len(set(values)) == 1

    # Слитая строка-группа: нумерация снята, все оставшиеся ячейки одинаковы.
    if len(set(numbered)) == 1 and len(numbered) > 1:
        return True

    # Одна оставшаяся ячейка — группа только при читаемой из неё категории.
    if len(numbered) == 1 and name_index < len(cells) and cells[name_index] == numbered[0]:
        return _group_category(numbered[0]) is not None
    return False


def _group_text(cells: list[str], name_index: int | None) -> str:
    """Текст строки-группы: первая непустая ячейка, не являющаяся нумерацией строки."""
    for index, cell in enumerate(cells):
        if not cell:
            continue
        if name_index is not None and index < name_index and _NUMERIC_CELL_RE.fullmatch(cell):
            continue
        return _flatten(cell)
    return ""


def _group_category(text: str) -> Category | None:
    """Категория по тексту строки-группы."""
    normalized = norm_text(text)
    if normalized.startswith("оборудован"):
        return Category.EQUIPMENT
    if normalized.startswith("материал"):
        return Category.MATERIAL
    return None


def _to_number(text: str) -> float:
    """Число из текста ячейки: пробелы убраны, запятая заменена точкой."""
    return float(re.sub(r"\s+", "", text).replace(",", "."))


def _parse_quantity_cell(cell: str) -> tuple[float | None, str | None, str | None]:
    """Разобрать ячейку количества: ``(quantity, unit, note)``.

    Числа на разных строках ячейки не склеиваются: разбирается только первая
    строка, а многострочные количества обрабатываются отдельно.
    """
    text = cell.strip()
    if not text:
        return None, None, None

    match = _QTY_RE.match(text)
    if match is None:
        return None, None, text.strip(_NOTE_TRIM_CHARS) or None

    quantity = _to_number(match.group(1))
    rest = match.group(2).strip()
    if not rest:
        return quantity, None, None

    unit_match = _UNIT_RE.match(rest)
    if unit_match is None:
        return quantity, None, rest.strip(_NOTE_TRIM_CHARS) or None

    token = unit_match.group(1)
    unit = "шт" if token.startswith("элемент") else fix_unit(token)
    tail = rest[unit_match.end() :].strip(_NOTE_TRIM_CHARS)
    return quantity, unit, tail or None


def _cell_lines(cell: str) -> list[str]:
    """Непустые строки ячейки без обрамляющих пробелов."""
    return [line.strip() for line in cell.splitlines() if line.strip()]


def _normalize_cell(text: str) -> str:
    """Текст ячейки без обрамляющих пробелов; внутренние переводы строк сохранены.

    Возврат каретки убирается, а строки обрезаются по краям: многострочное
    количество и многострочное наименование должны остаться различимыми, поэтому
    схлопывание в одну строку откладывается до момента использования.
    """
    return "\n".join(line.strip() for line in text.replace("\r", "\n").split("\n")).strip()


def _line_quantity(line: str) -> float | None:
    """Количество в начале строки ячейки или ``None``, если строка не числовая."""
    match = _LINE_QTY_RE.match(line)
    return None if match is None else _to_number(match.group(1))


def _split_quantity_lines(cell: str) -> list[float] | None:
    """Количества всех строк ячейки; ``None``, если числовых строк меньше двух."""
    quantities = [
        quantity
        for quantity in (_line_quantity(line) for line in _cell_lines(cell))
        if quantity is not None
    ]
    return quantities if len(quantities) >= 2 else None


def _split_name_lines(cell: str) -> list[str]:
    """Непустые строки ячейки наименования с снятым маркером списка."""
    return [
        _LIST_MARKER_RE.sub("", line).strip()
        for line in _cell_lines(cell)
        if _LIST_MARKER_RE.sub("", line).strip()
    ]


def _unit_of_line(line: str) -> str | None:
    """Единица измерения из строки ячейки единиц измерения."""
    rest = _LINE_QTY_RE.sub("", line, count=1).strip()
    if not rest:
        return None
    match = _UNIT_RE.match(rest)
    if match is None:
        return None
    token = match.group(1)
    return "шт" if token.startswith("элемент") else fix_unit(token)


def _match_name_lines(
    name_lines: list[str], count: int
) -> list[str] | None:
    """Сопоставить строки наименования со строками количеств.

    Возвращается либо ``count`` наименований (по одному на количество), либо
    ``None``, если сопоставить не удалось.
    """
    if len(name_lines) == count:
        return name_lines
    if len(name_lines) != count + 1:
        return None
    if not _COMMON_PREFIX_RE.search(name_lines[0]):
        return None

    prefix = _COMMON_PREFIX_RE.sub("", name_lines[0]).strip()
    if not prefix:
        return None
    return [f"{prefix} {line}" for line in name_lines[1:]]


def _parse_quantity_lines(
    qty_cell: str,
    name_cell: str,
    unit_cell: str,
    unit: str | None,
) -> tuple[list[tuple[str, float | None, str | None]], str | None]:
    """Разобрать многострочную ячейку количества.

    Returns:
        Кортеж из списка троек ``(name, quantity, unit)`` — по одной на
        сопоставленное наименование — и текста количеств, который не удалось
        сопоставить.
    """
    quantities = _split_quantity_lines(qty_cell)
    if quantities is None:
        return [], None

    name_lines = _split_name_lines(name_cell)
    matched = _match_name_lines(name_lines, len(quantities))
    if matched is None:
        return [], " ".join(_cell_lines(qty_cell))

    unit_lines = _cell_lines(unit_cell)
    per_line = len(unit_lines) == len(quantities)
    return [
        (
            name,
            quantity,
            _unit_of_line(unit_lines[index]) if per_line else unit,
        )
        for index, (name, quantity) in enumerate(zip(matched, quantities))
    ], None


def _flatten(text: str) -> str:
    """Текст в одну строку: переводы строк становятся пробелами, пробелы сворачиваются."""
    return " ".join(text.split())


def _first_line(text: str) -> str:
    """Первая непустая строка ячейки; пустая ячейка даёт ``''``.

    Ячейка количества разбирается построчно: «118\\nна стеллажах» — это количество
    118 с примечанием, а не склеенное число.
    """
    lines = _cell_lines(text)
    return lines[0] if lines else ""


def _looks_like_designation(text: str) -> bool:
    """Похоже ли значение колонки параметров на обозначение продукции.

    Обозначение — короткая запись с хотя бы одной цифрой и хотя бы одной
    заглавной буквой: «ШО-220/II УХЛ1». Запятая допустима только между двумя
    цифрами — это десятичная запятая («АБВ 2,5», «КВВГнг 4х1,5»); любая другая
    запятая («0,4 кВ, до 630 А», «РП-1, 220В») означает, что перед нами не
    обозначение.
    """
    flat = _flatten(text)
    if not flat or len(flat) > _DESIGNATION_LIMIT:
        return False
    for index, char in enumerate(flat):
        if char != ",":
            continue
        before = flat[index - 1] if index else ""
        after = flat[index + 1] if index + 1 < len(flat) else ""
        if not (before.isdigit() and after.isdigit()):
            return False
    return any(char.isdigit() for char in flat) and bool(_UPPER_RE.search(flat))


def _unique_cells(cells: list[str]) -> list[str]:
    """Непустые ячейки без повторов, в исходном порядке."""
    seen: list[str] = []
    for cell in cells:
        if cell and cell not in seen:
            seen.append(cell)
    return seen


def _is_work_name(name: str) -> bool:
    """Наименование начинается со слова-работы («монтаж», «прокладка» и так далее).

    Слова «установка» и «устройство» в списке намеренно нет: ими называют и
    оборудование («Устройство комплектное переносное», «Установка пожаротушения»).
    """
    return bool(_WORK_WORDS_RE.match(norm_text(name)))


def _is_machine_table(roles: dict[str, int]) -> bool:
    """Таблица машин и механизмов: есть колонка назначения и нет колонки единиц.

    Колонка назначения — «область применения» (стемы «област» и «применен»)
    либо «назначение» (стем «назначен»).
    """
    if "unit" in roles:
        return False
    purpose = roles.get("purpose")
    return purpose is not None


def _cell_at(cells: list[str], index: int | None) -> str:
    """Значение ячейки ``index``; отсутствующая колонка даёт пустую строку."""
    if index is None or index >= len(cells):
        return ""
    return cells[index].strip()


def _machine_from_row(
    doc: DocumentRecord,
    table: _Table,
    row_index: int,
    cells: list[str],
) -> MachineItem | None:
    """Собрать строку таблицы машин; ``None`` — строка машиной не является."""
    name_index = table.roles.get("name")
    name = _cell_at(cells, name_index)
    if not name or _ONLY_DIGITS_RE.fullmatch(name):
        return None

    mark = _flatten(_cell_at(cells, table.roles.get("mark"))) or None
    quantity, _, _ = _parse_quantity_cell(_first_line(_cell_at(cells, table.roles.get("qty"))))
    purpose = _flatten(_cell_at(cells, table.roles.get("purpose"))) or None

    return MachineItem(
        name=name,
        mark=mark,
        quantity=quantity,
        purpose=purpose,
        file=doc.path,
        table=table.number,
        row=row_index,
    )


def _position_from_row(
    doc: DocumentRecord,
    table: _Table,
    row_index: int,
    cells: list[str],
    group: str | None,
    category: Category | None,
    name_group: str | None = None,
    title: list[str] | None = None,
) -> tuple[list[Position], list[WorkItem], str | None]:
    """Собрать позиции и работы из строки данных.

    ``title`` — строка с общим названием, когда в самой строке только размеры.

    Returns:
        Кортеж из позиций строки, работ строки и текста предупреждения (или
        ``None``). Пустой список позиций означает, что строка позицией не является.
    """
    name_index = table.roles.get("name")
    qty_index = table.roles.get("qty")
    unit_index = table.roles.get("unit")

    # Ячейки читаются до нормализации: многострочные наименования и количества
    # сопоставляются построчно, а в ``rows`` таблицы лежат уже схлопнутые значения.
    raw_name = _raw_cell(table, row_index, name_index)
    raw_qty = _raw_cell(table, row_index, qty_index)
    raw_unit = _raw_cell(table, row_index, unit_index)

    name = _flatten(raw_name)
    designation: str | None = None
    designation_from_params = False
    if not name and _flatten(raw_qty):
        # Строка без наименования: имя берётся из подзаголовка таблицы, а обозначение
        # («КВВГнг 4х1,5») уходит в марку. Строка без количества позицией не является.
        designation = _flatten(_cell_at(cells, table.roles.get("mark")))
        if not designation:
            designation = _flatten(_cell_at(cells, table.roles.get("params")))
            designation_from_params = True
        if designation and any(char.isalpha() for char in designation):
            name = name_group or designation
            # ``raw_name`` используется для построчных количеств: там тоже должно
            # быть имя позиции, а не пустая строка.
            raw_name = name
    title_name = _flatten(_cell_at(title, name_index)) if title is not None else ""
    if title is not None:
        name = full_name(title_name, name)
    if not name or _ONLY_DIGITS_RE.fullmatch(name):
        return [], [], None

    if _is_work_name(name):
        return [], _works_from_row(doc, table, row_index, cells, name, title_name), None

    unit: str | None = fix_unit(_cell_at(cells, unit_index))

    quantity: float | None = None
    notes: list[str] = []
    confidence = 0.85

    # Многострочное количество проверяется первым: каждая строка ячейки даёт своё
    # количество, и сопоставление идёт со строками наименования и единиц.
    if _split_quantity_lines(raw_qty) is not None:
        parsed, quantity_note = _parse_quantity_lines(raw_qty, raw_name, raw_unit, unit)
        if quantity_note is not None:
            # Количеств больше, чем наименований: позиция одна, количество
            # неизвестно, а текст количеств уходит в примечание.
            notes.append(quantity_note)
            confidence = 0.5
            warning = (
                f"таблица {table.number}, строка {row_index}: "
                "несколько количеств, не удалось сопоставить с наименованиями"
            )
        else:
            positions = [
                _build_position(
                    doc,
                    table,
                    row_index,
                    cells,
                    group,
                    category,
                    full_name(title_name, line_name) if title_name else line_name,
                    line_quantity,
                    line_unit or unit,
                    notes,
                )
                for line_name, line_quantity, line_unit in parsed
            ]
            if title is not None:
                for position in positions:
                    add_title_mark(position, title, table.roles)
            return positions, [], None
    else:
        quantity, parsed_unit, note = _parse_quantity_cell(_first_line(raw_qty))
        if parsed_unit and not unit:
            unit = parsed_unit
        if note:
            notes.append(note)
        warning = None

    mark: str | None = None
    characteristics: str | None = None

    # В источнике остаётся строка как в документе, а пустые графы берутся из названия.
    values = with_title_cells(cells, title, table.roles) if title is not None else cells

    note_index = table.roles.get("note")
    note_text = _cell_at(values, note_index)
    if note_text:
        notes.append(note_text)

    dismantle_index = table.roles.get("dismantle")
    dismantle_text = _cell_at(values, dismantle_index)
    if dismantle_text:
        notes.append(f"демонтируемое: {dismantle_text}")

    mark_index = table.roles.get("mark")
    mark_text = _cell_at(values, mark_index)
    if mark_text:
        mark = _flatten(mark_text) or None

    params_index = table.roles.get("params")
    params_text = _cell_at(values, params_index)
    if params_text:
        # Без колонки марки короткое обозначение уходит в марку и не дублируется
        # в характеристиках. Обозначение из колонки параметров строки без
        # наименования становится маркой всегда.
        if designation_from_params:
            mark = designation
        elif mark is None and _looks_like_designation(params_text):
            mark = _flatten(params_text)
        else:
            characteristics = params_text

    position = _build_position(
        doc,
        table,
        row_index,
        cells,
        group,
        category,
        name,
        quantity,
        unit,
        notes,
        mark=mark,
        characteristics=characteristics,
        confidence=confidence,
    )
    if title is not None:
        add_title_mark(position, title, table.roles)
    return [position], [], warning


def _raw_cell(table: _Table, row_index: int, column: int | None) -> str:
    """Значение ячейки до нормализации: многострочные ячейки сохраняют строки."""
    if column is None:
        return ""
    offset = row_index - table.first_row_index
    if offset < 0 or offset >= len(table.rows):
        return ""
    cells = table.rows[offset]
    return cells[column] if column < len(cells) else ""


def _build_position(
    doc: DocumentRecord,
    table: _Table,
    row_index: int,
    cells: list[str],
    group: str | None,
    category: Category | None,
    name: str,
    quantity: float | None,
    unit: str | None,
    notes: list[str],
    mark: str | None = None,
    characteristics: str | None = None,
    confidence: float = 0.85,
) -> Position:
    """Собрать :class:`~tender.schema.Position` из разобранных частей строки."""
    return Position(
        name=name,
        mark=mark,
        unit=unit,
        quantity=quantity,
        category=category,
        group=group,
        section=(table.heading or "")[:_SECTION_LIMIT] or None,
        note="; ".join(notes) or None,
        characteristics=characteristics,
        sources=[
            SourceRef(
                file=doc.path,
                table=table.number,
                row=row_index,
                snippet=snippet(" | ".join(_unique_cells(cells))),
            )
        ],
        confidence=confidence,
    )


def _works_from_row(
    doc: DocumentRecord,
    table: _Table,
    row_index: int,
    cells: list[str],
    name: str,
    title_name: str = "",
) -> list[WorkItem]:
    """Работы строки данных: у каждого количества в ячейке своя работа.

    «Прокладка кабеля, в т.ч.: в лотке, в трубе» с числами 80 и 632 — две работы. Если
    числа с названиями не сошлись, работа одна, без количества, а числа остаются в ``mixed``.
    """

    def item(work: str, quantity: float | None, unit: str | None, mixed: str | None = None) -> WorkItem:
        return WorkItem(
            name=work,
            unit=unit,
            quantity=quantity,
            file=doc.path,
            section=table.heading,
            table=table.number,
            row=row_index,
            snippet=snippet(" | ".join(_unique_cells(cells))),
            mixed=mixed,
        )

    raw_qty = _raw_cell(table, row_index, table.roles.get("qty"))
    unit = job_unit(_flatten(_cell_at(cells, table.roles.get("unit"))))
    quantities = _split_quantity_lines(raw_qty)
    if quantities is None:
        quantity, own_unit, _ = _parse_quantity_cell(_first_line(raw_qty))
        return [item(name, quantity, unit or own_unit)]

    unit_lines = _cell_lines(_raw_cell(table, row_index, table.roles.get("unit")))
    units = [job_unit(line) for line in unit_lines]
    if len(set(units)) <= 1:
        units = (units or [None]) * len(quantities)
        units = units[: len(quantities)]
    lines = _split_name_lines(_raw_cell(table, row_index, table.roles.get("name")))
    names = _match_name_lines(lines, len(quantities))
    if names is lines and not all(_is_work_name(line) for line in lines):
        # Под общим названием стоят не работы, а их части: где чьё число, неизвестно.
        names = None
    if names is None or len(units) != len(quantities):
        same = units[0] if len(set(units)) == 1 else None
        return [item(name, None, same, " / ".join(_cell_lines(raw_qty)))]
    return [
        item(full_name(title_name, line) if title_name else line, quantity, line_unit)
        for line, quantity, line_unit in zip(names, quantities, units)
    ]


def _heading_level(paragraph: Paragraph) -> int:
    """Уровень заголовка Word; 0 — обычный абзац."""
    style = paragraph.style
    match = _HEADING_STYLE_RE.fullmatch((style.name if style is not None else None) or "")
    return int(match.group(1)) if match else 0


def _site_of(table: _Table) -> str | None:
    """Текст над таблицей, где назван её объект: подпись, а без него — заголовок раздела."""
    return table.heading if names_site(table.heading) else table.chapter


def _read_tables(doc: Document, heading: str | None) -> list[_Table]:
    """Прочитать таблицы тела документа в порядке следования."""
    tables: list[_Table] = []
    chapters: dict[int, str] = {}
    number = 0
    for child in doc.element.body.iterchildren():
        tag = _tag_name(child)
        if tag == "p":
            paragraph = Paragraph(child, doc)
            text = paragraph.text.strip()
            if text:
                heading = text
                if level := _heading_level(paragraph):
                    chapters = {above: title for above, title in chapters.items() if above < level}
                    chapters[level] = text
        elif tag == "tbl":
            # Вложенные таблицы (``tbl`` внутри ячейки) игнорируются.
            if any(_tag_name(parent) == "tc" for parent in child.iterancestors()):
                continue
            number += 1
            table = _read_table(number, Table(child, doc), heading)
            named = [title for _, title in sorted(chapters.items()) if names_site(title)]
            table.chapter = named[-1] if named else None
            tables.append(table)
    return tables


def _with_site(rows: list[_SiteRow], site: str | None) -> list[_SiteRow]:
    """Записать строкам текст, где назван их объект."""
    for row in rows:
        row.site = site
    return rows


def _is_column_numbers(cells: list[str]) -> bool:
    """Строка номеров граф под шапкой: «1 | 2 | 3», номера идут подряд с единицы."""
    numbers = _unique_cells([_flatten(cell) for cell in cells])
    return len(numbers) >= 2 and numbers == [str(n) for n in range(1, len(numbers) + 1)]


def _requirement_text(table: _Table) -> str:
    """Строки «параметр: значение» из таблицы требований."""
    lines: list[str] = []
    for index, cells in enumerate(table.rows):
        parts = [_flatten(cell) for cell in cells if _flatten(cell)]
        if len(parts) < 2 or (index == 0 and _is_column_numbers(cells)):
            continue
        lines.append(f"{parts[0]}: {parts[1]}")
    return "\n".join(lines)


def _repeats_product(table: _Table, offset: int) -> bool:
    """Строка с ещё одним параметром того же изделия: ячейки изделия объединены по вертикали."""
    if table.product_index is None or offset == 0:
        return False
    columns = (table.product_index, table.roles.get("qty"))
    above, row = table.rows[offset - 1], table.rows[offset]
    return all(_cell_at(above, index) == _cell_at(row, index) for index in columns)


def _required_products(doc: DocumentRecord, table: _Table) -> list[Position]:
    """Изделия таблицы требований: количества в ней нет, поэтому строки идут с пометкой."""
    positions: list[Position] = []
    for offset, cells in enumerate(table.rows):
        if _repeats_product(table, offset):
            continue
        name = _flatten(_cell_at(cells, table.product_index))
        if not any(char.isalpha() for char in name) or len(_unique_cells(cells)) < 2:
            continue
        position = _build_position(
            doc, table, table.first_row_index + offset, cells, None, None, name, None, None, []
        )
        position.flags.append(REQUIREMENTS_ONLY)
        positions.append(position)
    return positions


def _best_position(
    positions: list[Position], heading: str | None
) -> Position | None:
    """Позиция с наибольшим ``partial_ratio`` относительно заголовка таблицы требований.

    Простая проверка на подстроку недостаточна: формы слов в русском языке
    различаются, например «Шкаф ШЭ» и «Требования к шкафу ШЭ».
    """
    if not heading or not positions:
        return None

    target = norm_text(heading)
    best: Position | None = None
    best_score = 0.0
    for position in positions:
        score = fuzz.partial_ratio(norm_text(position.name), target)
        if score > best_score:
            best, best_score = position, score
    return best if best_score >= _REQUIREMENT_MIN_SCORE else None


def _apply_requirements(
    tables: list[_Table], built: dict[int, list[Position]]
) -> None:
    """Дописать текст таблиц требований в характеристики подходящих позиций."""
    for index, table in enumerate(tables):
        if not table.is_requirement or table.product_index is not None:
            continue

        text = _requirement_text(table)
        if not text:
            continue

        # Кандидаты — из ближайшей позиционной таблицы выше, заголовок — из таблицы требований.
        target: Position | None = None
        for previous in reversed(tables[:index]):
            if previous.is_requirement:
                continue
            target = _best_position(built.get(previous.number, []), table.heading)
            if target is not None:
                break

        if target is None:
            continue
        target.characteristics = (
            f"{target.characteristics}\n{text}" if target.characteristics else text
        )


def extract(
    doc: DocumentRecord, path: Path, llm: LLMClient | None = None
) -> ExtractResult:
    """Разобрать таблицы Word-документа на позиции.

    Абзацы документа в этой фазе не обрабатываются: извлекаются только таблицы.
    Позиционная таблица (есть колонки наименования и количества) даёт позиции,
    таблица требований дописывает характеристики уже найденным позициям, остальные
    таблицы (сигналы, характеристики, графики) пропускаются.

    Args:
        doc: Запись описи документа.
        path: Путь к файлу ``.docx``.
        llm: Клиент LLM; в этой фазе не используется.

    Returns:
        :class:`ExtractResult` с позициями и предупреждениями.
    """
    document = Document(path)
    tables = _read_tables(document, None)

    positions: list[Position] = []
    works: list[WorkItem] = []
    machines: list[MachineItem] = []
    warnings: list[str] = []
    built: dict[int, list[Position]] = {}
    group: str | None = None
    category: Category | None = None

    # Строки, из которых получилась работа или повтор изделия: (таблица, строка).
    done: set[tuple[int | None, int | None]] = set()

    for table in tables:
        # Подзаголовок внутри таблицы: строка, где заполнена только колонка
        # наименования и нет колонки категории («Кабель контрольный с медными
        # жилами»). Даёт имя строкам без наименования; сбрасывается на каждой
        # строке-группе, закрытой колонкой категории.
        name_group: str | None = None
        name_group_row: int | None = None
        lines: list[Line] = []
        if table.product_index is not None and table.is_requirement:
            positions.extend(_with_site(_required_products(doc, table), _site_of(table)))
            continue
        if table.is_requirement or "name" not in table.roles:
            continue

        if _is_machine_table(table.roles):
            table_machines = _read_machine_table(doc, table, warnings)
            machines.extend(_with_site(table_machines, _site_of(table)))
            continue

        if table.job_roles:
            works.extend(_object_works(doc, table))
            continue

        if "qty" not in table.roles:
            continue

        table_positions: list[Position] = []
        titles = size_titles(table.rows, table.roles)
        title_rows = set(titles.values())
        site = _site_of(table)
        for offset, cells in enumerate(table.rows):
            row_index = table.first_row_index + offset
            if offset in title_rows:
                continue
            if _repeats_product(table, offset):
                done.add((table.number, row_index))
                continue
            if _is_group_row(cells, table.roles.get("name")):
                text = _group_text(cells, table.roles.get("name"))
                group = text
                if names_site(text):
                    site = text
                category = _group_category(text)
                name_group = (
                    text
                    if any(not cell for cell in cells) and category is None
                    else None
                )
                name_group_row = row_index
                lines.append(_line(table, offset, heading=True))
                continue
            row_positions, row_works, warning = _position_from_row(
                doc,
                table,
                row_index,
                cells,
                group,
                category,
                name_group,
                table.rows[titles[offset]] if offset in titles else None,
            )
            table_positions.extend(_with_site(row_positions, site))
            works.extend(_with_site(row_works, site))
            if row_works:
                done.add((table.number, row_index))
            if warning is not None:
                warnings.append(warning)
            if row_positions:
                # Название берётся из строки над размерами или над строками без названия.
                title = titles.get(offset)
                if title is not None:
                    named = (table.first_row_index + title, table.rows[title][table.roles["name"]])
                elif name_group is not None and not _flatten(_cell_at(cells, table.roles["name"])):
                    named = (name_group_row, name_group)
                else:
                    named = (None, "")
                lines.append(_line(table, offset, title=named[0], title_name=named[1]))

        set_branches(table_positions, BranchReader().table(lines, table.number, table.heading or ""))
        built[table.number] = table_positions
        positions.extend(table_positions)

    _apply_requirements(tables, built)
    done.update((source.table, source.row) for item in positions for source in item.sources)
    done.update((machine.table, machine.row) for machine in machines)
    return ExtractResult(
        positions=positions,
        works=works,
        machines=machines,
        warnings=warnings,
        leftovers=Leftovers(rows=_left_rows(doc, tables, done)),
    )


def _line(
    table: _Table, offset: int, heading: bool = False, title: int | None = None, title_name: str = ""
) -> Line:
    """Строка таблицы для поиска состава. Номер стоит в одной из граф левее названия."""
    cells = table.rows[offset]
    name_index = table.roles["name"]
    number = next((cell for cell in cells[:name_index] if label_of(cell) is not None), "")
    text = _group_text(cells, name_index) if heading else _flatten(_cell_at(cells, name_index))
    return Line(
        row=table.first_row_index + offset,
        number=number,
        name=text,
        counted=any(char.isdigit() for char in _cell_at(cells, table.roles.get("qty"))),
        filled=any(cell.strip() and _flatten(cell) != text for cell in cells[name_index + 1 :]),
        heading=heading,
        title=title,
        title_name=title_name,
    )


def _object_works(doc: DocumentRecord, table: _Table) -> list[WorkItem]:
    """Работы таблицы, которая начинается с объекта: у каждой своё название и объём."""
    jobs = table.model_copy(update={"roles": table.job_roles})
    works: list[WorkItem] = []
    objects = {_flatten(_cell_at(cells, table.roles["name"])) for cells in table.rows}
    for offset, cells in enumerate(table.rows):
        name = _flatten(_cell_at(cells, table.job_roles["name"]))
        whole = _flatten(_cell_at(cells, table.roles["name"]))
        if offset in table.merged_jobs or not any(char.isalpha() for char in name):
            continue
        if len(set(filter(None, cells))) == 1:  # заголовок на всю ширину
            continue
        found = _works_from_row(doc, jobs, table.first_row_index + offset, cells, name)
        for work in found:
            # Объект, общий на всю таблицу, ничего не уточняет.
            work.note = f"объект: {snippet(whole)}" if whole and len(objects) > 1 else None
        works.extend(found)
    return works


def _object_supply(doc: DocumentRecord, table: _Table) -> list[LeftRow]:
    """Материалы, записанные рядом с работами: в перечень не идут, но и не пропадают."""
    rows: list[LeftRow] = []
    for offset, cells in enumerate(table.rows):
        parts = [_flatten(_cell_at(cells, table.supply_roles.get(role))) for role in ("name", "unit", "qty")]
        if any(char.isalpha() for char in parts[0]) and len(set(filter(None, cells))) > 1:
            row = left_row(
                [part for part in parts if part],
                WITH_WORK,
                file=doc.path,
                table=table.number,
                row=table.first_row_index + offset,
            )
            # Подпись называет работы, поэтому на вид строки она не влияет.
            row.table_title = (table.heading or "")[:_SECTION_LIMIT]
            rows.append(row)
    return rows


def _left_rows(
    doc: DocumentRecord, tables: list[_Table], done: set[tuple[int | None, int | None]]
) -> list[LeftRow]:
    """Строки таблиц с количеством, из которых ничего не получилось.

    В таблицах требований число с единицей — параметр изделия, они не проверяются.
    """
    rows: list[LeftRow] = []
    for table in tables:
        if table.is_requirement:
            continue
        if table.job_roles:
            rows.extend(_object_supply(doc, table) if table.supply_roles else [])
            continue
        read = {"name", "qty"} <= table.roles.keys()
        for offset, cells in enumerate(table.rows):
            number = table.first_row_index + offset
            if (table.number, number) in done:
                continue
            if is_quantity_row(distinct_cells(cells)) or (
                read and lost_in_table(cells, table.roles["qty"])
            ):
                rows.append(
                    left_row(
                        distinct_cells(cells),
                        LOST_ROW if read else UNREAD_TABLE,
                        (table.heading or "")[:_SECTION_LIMIT],
                        file=doc.path,
                        table=table.number,
                        row=number,
                    )
                )
    return rows


def _read_machine_table(
    doc: DocumentRecord, table: _Table, warnings: list[str]
) -> list[MachineItem]:
    """Прочитать таблицу машин и механизмов: строки уходят в ``machines``.

    Многострочные количества в такой таблице не сопоставляются с наименованиями
    построчно: каждая строка даёт одну машину, а весь текст количеств уходит в
    предупреждение, если сопоставить его не удалось.
    """
    machines: list[MachineItem] = []
    for offset, cells in enumerate(table.rows):
        row_index = table.first_row_index + offset
        if _is_group_row(cells, table.roles.get("name")):
            continue

        name = _flatten(_cell_at(cells, table.roles.get("name")))
        if not name or _ONLY_DIGITS_RE.fullmatch(name):
            continue

        qty_cell = _cell_at(cells, table.roles.get("qty"))
        quantities = _split_quantity_lines(qty_cell)
        if quantities is None:
            machine = _machine_from_row(doc, table, row_index, cells)
            if machine is not None:
                machines.append(machine)
            continue

        name_lines = _split_name_lines(name)
        matched = _match_name_lines(name_lines, len(quantities))
        if matched is None:
            warnings.append(
                f"таблица {table.number}, строка {row_index}: "
                "несколько количеств, не удалось сопоставить с наименованиями"
            )
            machine = _machine_from_row(doc, table, row_index, cells)
            if machine is not None:
                machines.append(machine)
            continue

        mark = _flatten(_cell_at(cells, table.roles.get("mark"))) or None
        purpose = _flatten(_cell_at(cells, table.roles.get("purpose"))) or None
        for line_name, quantity in zip(matched, quantities):
            machines.append(
                MachineItem(
                    name=line_name,
                    mark=mark,
                    quantity=quantity,
                    purpose=purpose,
                    file=doc.path,
                    table=table.number,
                    row=row_index,
                )
            )
    return machines
