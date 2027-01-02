"""Разбор спецификаций и ведомостей на листах PDF: строки таблицы в позиции.

Модуль работает только на разметке страницы (:class:`~tender.pdf.table.RawTable`):
строки таблицы раскладываются по ролям колонок, строки-группы задают группу и
раздел последующих позиций, а строки штампа, нумерации колонок и повторного
заголовка отбрасываются. Обращений к LLM здесь нет: ``llm`` принимается
вызывающим кодом и будет использован позже.
"""

from __future__ import annotations

from collections import deque
import heapq
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from statistics import median
from typing import TYPE_CHECKING, Any

import pdfplumber
from pydantic import BaseModel, Field

from tender.extract.base import ExtractResult, name_similarity, snippet
from tender.extract.job_tables import JobTables, add_jobs, take_left_jobs
from tender.extract.left_rows import SheetAccount, TableUse
from tender.extract.branches import BranchReader, Line, set_branches
from tender.extract.size_rows import add_title_mark, full_name, is_section_title, size_titles, with_title_cells
from tender.extract.split_names import is_name_tail
from tender.extract.vor_formula import U, fix_unit
from tender.llm.client import LLMResponseError, LLMUnavailable, PromptTooLarge
from tender.llm.prompts import load_prompt
from tender.pdf.clean import (
    layout_from_pdf_page,
    layout_from_words,
    page_needs_ocr,
    stamp_keyword_count,
)
from tender.pdf.layout import layout_text
from tender.pdf.quantity_rows import quantity_rows
from tender.pdf.table import (
    RawTable,
    compact,
    find_tables,
    join_lines,
    markdown_tables,
)
from tender.pdf.spec_pages import ForeignTables, is_spec_table
from tender.schema import QTY_MIXED
from tender.sites import names_site
from tender.work_words import JobKind

if TYPE_CHECKING:  # pragma: no cover - только для подсказок типов
    from tender.ingest.inventory import DocumentRecord
    from tender.pdf.layout import PageLayout
    from tender.schema import Position

__all__ = [
    "PageData",
    "TableContext",
    "TableResult",
    "extract",
    "iter_pages",
    "page_context",
    "page_tables",
    "sheet_tables",
    "page_text",
    "sheet_positions",
    "table_positions",
]

# Лист не больше А4 — текстовая часть, в пунктах с запасом на поля сканера.
_TEXT_SHEET_MAX = 900.0

# Шифр текстовой части, спецификации или ведомости: «….ТЧ», «….СО2», «….ВОР».
_TEXT_CODE_RE = re.compile(r"[.\-/](?:ТЧ|СО|С|ВОР|ВР|ВМ)\d*$")

#: Уверенность позиции в разобранной таблице с ролями name и qty.
_CONFIDENCE_CLEAN = 0.6

#: Уверенность позиции в таблице, роли или количества в которой не сошлись.
_CONFIDENCE_UNCLEAN = 0.4

#: Уверенность позиции, разобранной моделью по неразобранной таблице.
_CONFIDENCE_LLM = 0.7

#: Штраф к уверенности позиции, если количество модели не подтвердилось строками.
_QTY_PENALTY = 0.2

#: Множитель уверенности для страниц, распознанных OCR.
_OCR_FACTOR = 0.8

#: Доля строк с числовым количеством, после которых таблица считается чистой.
#: Достаточно одной строки с числом: у остальных таблиц количество стоит только
#: в ячейке с единицей измерения или вынесено в подпись.
_CLEAN_QTY_SHARE = 0.8

#: Минимальное число ячеек-номеров в строке, которая считается нумерацией колонок.
_MIN_NUMBER_CELLS = 3

#: Минимальное число совпадений со штампом, чтобы строка считалась штампом.
_MIN_STAMP_HITS = 2

#: Минимальное число совпадений с заголовком, чтобы строка считалась повтором.
_MIN_HEADER_HITS = 2

#: Разрыв до предыдущей строки, после которого строка без количества не
#: считается продолжением предыдущей позиции (в медианах разрывов таблицы).
_CONTINUATION_GAP_FACTOR = 1.5

#: Количество с единицей измерения в ячейке количества.
_QTY_RE = re.compile(r"^\s*(\d+(?:[ \u00a0]\d{3})*(?:[.,]\d+)?)\s*(.*)$")

#: Целое число в ячейке: строка из таких ячеек — нумерация колонок.
_INT_RE = re.compile(r"^\d+$")

#: Ссылка на лист другой спецификации: «лист 2», «см. лист 3», «л.2», «листы 2, 3».
_SHEET_REF_RE = re.compile(
    r"(?i)^\s*(?:см\.?\s*)?(?:лист[ыа]?|л\.)\s*\d+(?:\s*(?:,|и|-)\s*\d+)*\s*$"
)

#: Слово-марка, по которому текст уходит в поле ``gost``.
_GOST_WORD_RE = re.compile(r"(?i)^\s*(?:гост|ост|ту|сто)\b")

#: Единица с множителем: «100 шт.», «1000 м3».
_COUNTED_UNIT_RE = re.compile(r"\s*\d{2,}\s*[^\W\d]")

#: Целиком ячейка примечания, состоящая из единицы измерения.
_UNIT_ONLY_RE = re.compile(r"^\s*" + U + r"\.?\s*$")

#: Окороченные написания единиц измерения в хвосте ячейки количества.
_UNIT_KEYS: dict[str, str] = {
    "мп": "м",
    "пм": "м",
    "тн": "т",
    "м³": "м3",
    "м²": "м2",
}

#: Написания единиц, которым можно верить в графе единиц: справочник и редкие единицы ведомостей.
#: Всё прочее («чертеже», «0,1») — обрывок соседнего текста, а не единица.
_UNIT_NAMES = (
    r"шт|компл|к-т|п\.?\s*м|м\.?\s*п|м[23²³]?|кв\.?\s*м|куб\.?\s*м|м\.?\s*кв|м\.?\s*куб|пог\.?\s*м|км|см|мм|га"
    r"|кг|г|т\.?\s*н|тн|т|мл|л|пар[аы]?|рул(?:он)?|уп(?:ак)?(?:овка)?|набор|лист|бухт[аы]?|бут(?:ылка)?|банк[аи]"
    r"|бал(?:лон)?|кат(?:ушк[аи])?|сек(?:ц(?:ия)?)?|систем[аы]?|точ(?:ка|ек)|цеп[ьи]|канал|жил[аы]?|мест[оа]?"
    r"|меш(?:ок)?|ящ(?:ик)?|кор(?:обка)?|пач(?:ка)?|наб|бар(?:абан)?|фл(?:акон)?|туб[аы]?|тюбик|ведр[оа]|блок|модуль"
    r"|узел|порт|лиц(?:ензия)?|(?:усл\.?\s*)?ед|экз|изд|хлыст|отрезок|метр(?:а|ов)?|дм[23²³]|см[23²³]|гр(?:уппа)?"
)
_KNOWN_UNIT_RE = re.compile(rf"(?:тыс\.?\s*|\d+\s*)?(?:{_UNIT_NAMES})\.?")

#: Единица среди другого текста строки.
#: «Блок», «узел», «порт» и подобные в тексте — обычно часть названия, а не единица.
_UNIT_WORD_RE = re.compile(
    r"(?<![а-яёa-z.])(?!(?:блок|модуль|узел|порт|группа|отрезок|хлыст|ведр[оа]|туб[аы]?|ед|изд|экз)(?![а-яёa-z\d]))"
    rf"(?:{_UNIT_NAMES})(?![а-яёa-z\d])"
)

#: Слово «количество» в начале шапки: «Кол.», «Кол-во», «Количество».
_QTY_TITLE_RE = re.compile(r"кол(?:ич[а-яё]*|\s*-?\s*во)?(?![а-яё])\.?")

#: Единица в начале остатка шапки: «шт», «(м)», «шт на 1 узел».
_HEADER_UNIT_RE = re.compile(rf"[\s,.:;(\[]*({_UNIT_NAMES})(?![а-яё\d])")

#: Единица в конце наименования: «Кабель силовой, м».
_NAME_UNIT_RE = re.compile(rf",\s*({_UNIT_NAMES})\.?\s*$")

#: Префиксы категорий по компактной форме строки-группы.
_EQUIPMENT_PREFIXES = ("оборудован",)
_MATERIAL_PREFIXES = ("материал", "издели", "кабел")

#: Окороченные написания слов о демонтаже в подписи таблицы и в названии листа.
_DEMONTAGE_STEMS = ("демонтаж", "демонтир", "существующ")

#: Слово о демонтаже, которое ищется в подписи и названии листа целиком.
_DEMONTAGE_WORD = "снимаем"

#: Заголовки колонок, значения которых уходят в характеристики через двоеточие.
_CHAR_ROLES = ("mass", "supplier")

#: Разделитель ячеек в сниппете строки.
_SNIPPET_SEP = " | "

#: Разделитель пар «заголовок: значение» в характеристиках.
_CHAR_SEP = "; "

#: Разделитель слов при склейке продолжения наименования.
_NAME_SEP = " "

#: Пробелы во всех формах.
_SPACES_RE = re.compile(r"\s+")

#: Символы, удаляемые по краям наименования.
_NAME_EDGES = " ,;:-–—"

#: Символы, удаляемые по краям ячейки примечания.
_NOTE_EDGES = " ,;:"

#: Символы, удаляемые по краям хвоста ячейки количества.
_TAIL_EDGES = " ,;:"

#: Символы, удаляемые по краям ячейки обозначения.
_MARK_EDGES = " ,;:"

#: Символы, удаляемые по краям gost-наименования.
_GOST_EDGES = " ,;:"

#: Символы, удаляемые по краям значения характеристики.
_VALUE_EDGES = " ,;:"

#: Символы, удаляемые по краям строки-группы.
_GROUP_EDGES = " ,;:-–—"

#: Текст примечания сборочной единицы.
_ASSEMBLY_NOTE = "сборочная единица"

#: Текст предупреждения о пропущенном скане.
_SCAN_WARNING = "{path}: стр. {page} — скан, OCR отключён, страница пропущена"

#: Текст предупреждения о пропущенной странице без разметки.
_NO_LAYOUT_WARNING = "{path}: стр. {page} — разметка страницы недоступна, страница пропущена"

#: Текст предупреждения о листе, на котором разбор таблиц завершился ошибкой.
_SHEET_ERROR_WARNING = "{path}: стр. {page} — таблицы не разобраны, проверьте лист вручную: {error}"

#: Текст предупреждения о пропущенном листе распознавания.
_OCR_WARNING = "{path}: стр. {page} — лист распознавания не разобран, страница пропущена"

#: Текст предупреждения об ошибке распознавания страницы.
_OCR_ERROR_WARNING = "{path}: стр. {page} — ошибка OCR ({error}), страница пропущена"

#: Текст предупреждения о строке без наименования.
_NO_NAME_WARNING = "{path}: стр. {page}, таблица {table}, строка {row} — строка без наименования пропущена"

#: Текст предупреждения о неразобранном листе Markdown.
_MARKDOWN_WARNING = "{path}: стр. {page} — лист распознавания не содержит таблиц"

#: Максимальный размер пакета строк таблицы для модели, в символах.
_MAX_CHARS = 12000

#: Число строк, повторяемых в начале следующего пакета.
_OVERLAP_ROWS = 2

#: Минимальное сходство наименования позиции с текстом её строк, в процентах.
_MIN_SIMILARITY = 70

#: Префикс строки в пользовательском тексте модели.
_ROW_PREFIX = "r"

#: Заголовок колонок в первой строке пользовательского текста.
_HEADER_LABEL = "Столбцы: "

#: Разделитель ячеек строки в пользовательском тексте.
_CELL_SEP = " | "

#: Числа в тексте строк таблицы: проверка количества, которое вернула модель.
_NUM_RE = re.compile(r"\d+(?:[ \u00a0]\d{3})*(?:[.,]\d+)?")

#: Текст предупреждения о нескольких количествах в одной строке таблицы.
_MIXED_QTY_WARNING = (
    "{path}: стр. {page}, таблица {table}, строка {row} — "
    "несколько количеств, не удалось разнести по позициям"
)

#: Текст предупреждения о недоступной модели при разборе таблицы.
_LLM_UNAVAILABLE_WARNING = (
    "{path}: стр. {page}, таблица {table} — LLM недоступен, оставшиеся строки переданы правилам: {error}"
)

#: Текст предупреждения о неразобранной модели таблицей.
_LLM_ERROR_WARNING = (
    "{path}: стр. {page}, таблица {table} — LLM не разобрал строки {first}–{last}, "
    "оставшиеся строки переданы правилам: {error}"
)

#: Текст предупреждения о позиции с неизвестными строками таблицы.
_LLM_UNKNOWN_ROW_WARNING = (
    "{path}: стр. {page}, таблица {table} — позиция «{name}» отброшена: "
    "строки {rows} отсутствуют в таблице"
)

#: Текст предупреждения о позиции, которой нет в тексте строк.
_LLM_NAME_WARNING = (
    "{path}: стр. {page}, таблица {table} — позиция «{name}» отброшена: "
    "наименование не найдено в тексте строк {rows}"
)

#: Тип документа «ведомость объёмов работ»: её таблицы разбираются все.
_VOR_TYPE = "VOR"

#: Таблицы, где поставки не бывает: каждая строка — наладка, испытание или машина.
_ONLY_JOBS = (JobKind.TEST, JobKind.MACHINE)

#: Единицы массы: рядом с графой массы они относятся к ней, а не к количеству;
#: в них же покупают то, что наносят по площади.
_MASS_UNITS = frozenset({"кг", "т"})

#: Соответствие значения category из ответа модели.
_CATEGORIES = {"equipment": "equipment", "material": "material"}


@dataclass(slots=True)
class TableContext:
    """Контекст таблицы: документ, лист и номер таблицы в документе.

    Attributes:
        doc_path: Путь к документу пакета тендера.
        page: Номер листа, на котором стоит таблица.
        table_no: Номер таблицы в документе, начиная с 1.
        sheet_code: Шифр листа или ``''``.
        sheet_title: Название листа или ``''``.
        ocr: True, когда лист получен распознаванием.
        drawing: True, когда лист — чертёж.
    """

    doc_path: str
    page: int
    table_no: int
    sheet_code: str = ""
    sheet_title: str = ""
    ocr: bool = False
    drawing: bool = False


@dataclass(slots=True)
class PageData:
    """Данные одной страницы документа.

    Attributes:
        number: Номер страницы, начиная с 1.
        layout: Разметка страницы или ``None``.
        markdown: Текст распознавания или ``None``.
        ocr: True, когда страница получена распознаванием.
        skipped: True, когда страница не разбирается: в ней только ищутся неучтённые строки.
    """

    number: int
    layout: PageLayout | None = None
    markdown: str | None = None
    ocr: bool = False
    skipped: bool = False


class TableResult(BaseModel):
    """Результат разбора одной таблицы.

    Attributes:
        positions: Поставочные позиции таблицы.
        dismantled: Позиции демонтажа: не поставка, а разбор существующего.
        warnings: Предупреждения разбора.
        dropped: Число отброшенных строк.
        llm_calls: Число обращений к клиенту LLM, включая деление пакетов.
        used: Номера строк таблицы (с 1), которые стали позициями.
        headings: Номера строк таблицы (с 1), которые оказались заголовками разделов.
    """

    positions: list[Any] = Field(default_factory=list)
    dismantled: list[Any] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    dropped: int = 0
    llm_calls: int = 0
    used: set[int] = Field(default_factory=set)
    headings: set[int] = Field(default_factory=set)


def _cell(row: list[str], index: int | None) -> str:
    """Ячейка строки по индексу колонки; вне строки — пустая строка."""
    if index is None or not 0 <= index < len(row):
        return ""
    return row[index].strip()


def _is_empty_row(row: list[str]) -> bool:
    """True, когда в строке нет ни одного непустого слова."""
    return not any(cell.strip() for cell in row)


def _is_number_row(row: list[str]) -> bool:
    """True, когда строка — нумерация колонок: сплошные целые числа по возрастанию.

    Непустых ячеек должно быть не меньше :data:`_MIN_NUMBER_CELLS`, и числа должны
    идти подряд, начиная с 1: это «1 2 3 4 5 6», а не количество и позиция.
    """
    values = [cell.strip() for cell in row if cell.strip()]
    if len(values) < _MIN_NUMBER_CELLS:
        return False
    if not all(_INT_RE.fullmatch(value) for value in values):
        return False
    numbers = [int(value) for value in values]
    return numbers == list(range(1, len(numbers) + 1))


def _is_header_row(row: list[str], header: list[str]) -> bool:
    """True, когда строка повторяет заголовок таблицы.

    Сравнение идёт по компактной форме: не меньше :data:`_MIN_HEADER_HITS` ячеек
    строки должны совпасть с ячейками заголовка.
    """
    values = {compact(cell) for cell in row if cell.strip()}
    if not values:
        return False
    known = {compact(cell) for cell in header if cell.strip()}
    return len(values & known) >= _MIN_HEADER_HITS


def _is_stamp_row(row: list[str]) -> bool:
    """True, когда строка — обрывок штампа: в ней не меньше двух категорий."""
    return stamp_keyword_count(" ".join(row)) >= _MIN_STAMP_HITS


def _is_dismantling(text: str) -> bool:
    """True, когда в подписи таблицы или в названии листа есть слова демонтажа."""
    value = compact(text)
    if not value:
        return False
    if _DEMONTAGE_WORD in value:
        return True
    return any(stem in value for stem in _DEMONTAGE_STEMS)


def _group_category(text: str) -> str | None:
    """Категория позиции по строке-группе или ``None``.

    Args:
        text: Текст строки-группы.

    Returns:
        ``'equipment'``, ``'material'`` или ``None``.
    """
    value = compact(text)
    if any(value.startswith(prefix) for prefix in _EQUIPMENT_PREFIXES):
        return "equipment"
    if any(value.startswith(prefix) for prefix in _MATERIAL_PREFIXES):
        return "material"
    return None


def _clean_name(text: str) -> str:
    """Наименование: пробелы схлопнуты, мусор по краям срезан."""
    return _SPACES_RE.sub(" ", text).strip(_NAME_EDGES)


def _quantity_of(text: str) -> tuple[float | None, str]:
    """Количество и хвост ячейки количества.

    Разряды числа, разделённые пробелами, склеиваются, запятая становится точкой.
    Хвост — то, что осталось после числа; единицей измерения он станет позже.

    Args:
        text: Текст ячейки количества.

    Returns:
        Пара ``(количество, хвост)``; количество равно ``None``, если ячейка не
        начинается с числа.
    """
    match = _QTY_RE.match(text)
    if match is None:
        return None, ""
    number = re.sub(r"[ \u00a0]", "", match.group(1)).replace(",", ".")
    return float(number), match.group(2).strip()


#: Латинские буквы, которые OCR путает с кириллицей («M» → «М», «TY» → «ТУ»).
_LATIN_TO_CYR = str.maketrans("ABCEHKMOPTXYaceopxyr", "АВСЕНКМОРТХУасеорхуг")


def _cyr_word(text: str) -> str:
    """Короткое слово без цифр из латинских двойников — кириллицей; иначе как есть."""
    stripped = text.strip()
    if 0 < len(stripped) <= 6 and not any(ch.isdigit() for ch in stripped):
        return stripped.translate(_LATIN_TO_CYR)
    return stripped


def _unit_text(text: str) -> str:
    """Написание единицы для сравнения: латинские двойники кириллицей, нижний регистр."""
    return _cyr_word(text).lower()


def _unit_from_tail(tail: str) -> str | None:
    """Единица измерения из хвоста ячейки количества или ``None``.

    Хвост разбирается как сырое написание: из него снимаются точки и пробелы,
    применяются частные замены («мп» -> «м», «м³» -> «м3») и результат
    прогоняется через :func:`tender.extract.vor_formula.fix_unit`.
    """
    tail = _unit_text(tail)
    if not _UNIT_ONLY_RE.match(tail):
        return None
    key = re.sub(r"[.\s]", "", tail)
    if not key:
        return None
    return fix_unit(_UNIT_KEYS.get(key, key))


def _unit_from_note(text: str) -> str | None:
    """Единица измерения из ячейки, целиком состоящей из единицы, иначе ``None``."""
    text = _unit_text(text)
    if not _UNIT_ONLY_RE.match(text):
        return None
    return fix_unit(text)


def _unit_of_cell(text: str) -> str | None:
    """Единица из графы единиц или ``None``, если там что-то другое."""
    written = " ".join(_unit_text(word) for word in text.split())
    unit = fix_unit(written)
    return unit if _KNOWN_UNIT_RE.fullmatch(written) or _KNOWN_UNIT_RE.fullmatch(unit or "") else None


def _paired_quantity(qty_text: str, unit_text: str) -> list[tuple[float, str]]:
    """Пары «количество, единица» одной поставки: «м / кг» и «120 / 95,5».

    Одно и то же количество пишут в двух единицах через дробь, порядок в графах общий.
    Первой идёт единица закупки: обычно это первая из написанных, но площадь покрытия
    уступает массе — краску и мастику покупают по массе.

    Returns:
        Пары в порядке важности; пустой список, если ячейки устроены иначе.
    """
    units = [_unit_of_cell(re.sub(r"\s+(?=[23]\b)", "", part)) for part in unit_text.split("/")]
    numbers = [_quantity_of(part.strip()) for part in qty_text.split("/")]
    if len(units) < 2 or len(units) != len(numbers):
        return []
    pairs = [(number, unit) for (number, tail), unit in zip(numbers, units) if not tail]
    if len(pairs) != len(units) or any(number is None or unit is None for number, unit in pairs):
        return []
    if pairs[0][1] == "м2":
        pairs.sort(key=lambda pair: pair[1] not in _MASS_UNITS)
    return pairs


def _unit_of_header(table: RawTable) -> str | None:
    """Единица, указанная в шапке графы количества: «Кол., шт», «Количество (м)», «Кол-во шт»."""
    index = table.roles.get("qty")
    if index is None or not 0 <= index < len(table.header):
        return None
    text = " ".join(table.header[index].lower().split())
    title = _QTY_TITLE_RE.match(text)
    tail = text[title.end() :] if title else text.partition(",")[2]
    unit = _HEADER_UNIT_RE.match(tail)
    return fix_unit(unit.group(1)) if unit else None


def _is_mass_note(table: RawTable, row: list[str], note: str) -> bool:
    """True, когда «кг» в примечании поясняет графу массы той же строки."""
    return bool(_cell(row, table.roles.get("mass"))) and _unit_from_note(note) in _MASS_UNITS


def _units_in_rows(table: RawTable, rows: list[list[str]]) -> set[str]:
    """Единицы, которые написаны в строках таблицы или в шапке графы количества.

    Графа массы не учитывается: «кг» в ней — масса изделия, а не единица количества.
    В наименовании единицей считается только его конец.
    """
    name, mass, note = (table.roles.get(role) for role in ("name", "mass", "note"))
    found: set[str | None] = {_unit_of_header(table)}
    for row in rows:
        for index, cell in enumerate(row):
            text = cell.lower().strip()
            if index == mass or (index == note and _is_mass_note(table, row, text)):
                continue
            if index == name:
                tail = _NAME_UNIT_RE.search(text)
                found.add(fix_unit(tail.group(1)) if tail else None)
                continue
            found.add(_unit_of_cell(text))
            found.update(fix_unit(match.group()) for match in _UNIT_WORD_RE.finditer(text))
    return {unit for unit in found if unit}


def _is_parent_row(table: RawTable, offset: int) -> bool:
    """True для заголовка с номером: в строке только «1» и название, а ниже идёт «1.1»."""
    pos_index, name_index = table.roles.get("pos"), table.roles.get("name")
    row = table.rows[offset]
    number = _cell(row, pos_index).rstrip(".")
    if not number or any(
        cell.strip() for index, cell in enumerate(row) if index not in (pos_index, name_index)
    ):
        return False
    below = next((_cell(item, pos_index) for item in table.rows[offset + 1 :] if _cell(item, pos_index)), "")
    return below.startswith(f"{number}.") and below.rstrip(".") != number


def _mark_and_gost(text: str) -> tuple[str | None, str | None]:
    """Обозначение и ГОСТ из ячейки обозначения.

    Текст, начинающийся со слова ГОСТ, ОСТ, ТУ или СТО, уходит в ``gost``, а
    обозначение остаётся пустым.

    Args:
        text: Текст ячейки обозначения.

    Returns:
        Пара ``(mark, gost)``; отсутствующее значение равно ``None``.
    """
    value = text.strip(_MARK_EDGES)
    if not value:
        return None, None
    first, _, rest = value.partition(" ")
    standard = _cyr_word(first).upper()
    if standard in {"ГОСТ", "ОСТ", "ТУ", "СТО"} and standard != first:
        value = f"{standard} {rest}".strip()  # «TY 3449-001» после OCR → «ТУ 3449-001»
    if _GOST_WORD_RE.match(value):
        return None, value.strip(_GOST_EDGES) or None
    return value, None


def _mixed_warning(ctx: TableContext, row_no: int) -> str:
    """Предупреждение о строке, где количеств несколько."""
    return _MIXED_QTY_WARNING.format(
        path=ctx.doc_path, page=ctx.page, table=ctx.table_no, row=row_no
    )


def _is_sheet_reference(text: str) -> bool:
    """True, когда ячейка — ссылка на лист другой спецификации («лист 2», «л.2»)."""
    return bool(_SHEET_REF_RE.match(text))


def _characteristics(table: RawTable, row: list[str]) -> str | None:
    """Характеристики из колонок массы и поставщика: «<заголовок>: <значение>»."""
    parts: list[str] = []
    for role in _CHAR_ROLES:
        value = _cell(row, table.roles.get(role)).strip(_VALUE_EDGES)
        if not value:
            continue
        index = table.roles[role]
        header = table.header[index].strip() if index < len(table.header) else ""
        parts.append(f"{header}: {value}" if header else value)
    return _CHAR_SEP.join(parts) or None


def _source_ref(
    table: RawTable | None, ctx: TableContext, row_no: int, row: list[str], ocr: bool
) -> Any:
    """Ссылка на строку таблицы: документ, лист, таблица, строка и сниппет."""
    from tender.schema import SourceRef

    return SourceRef(
        file=ctx.doc_path,
        page=ctx.page,
        table=ctx.table_no,
        row=row_no,
        snippet=snippet(_SNIPPET_SEP.join(cell.strip() for cell in row)),
        sheet_code=ctx.sheet_code or None,
        sheet_title=ctx.sheet_title or None,
        ocr=ocr,
        drawing=ctx.drawing,
    )


def _confidence(ocr: bool, base: float = _CONFIDENCE_CLEAN) -> float:
    """Уверенность позиции: распознанные страницы дают её на :data:`_OCR_FACTOR` меньше."""
    return base * _OCR_FACTOR if ocr else base


def _median_gap(table: RawTable) -> float:
    """Медиана разрывов между строками таблицы; 0.0, когда разрывов нет."""
    return median(table.row_gaps) if table.row_gaps else 0.0


def _is_continuation(table: RawTable, gap: float | None) -> bool:
    """True, когда строка без количества продолжает предыдущую позицию.

    Продолжением строка считается в таблице без вертикальных линий и только когда
    разрыв до предыдущей строки не больше
    :data:`_CONTINUATION_GAP_FACTOR` медианы разрывов таблицы.
    """
    if table.ruled or gap is None:
        return False
    limit = _median_gap(table) * _CONTINUATION_GAP_FACTOR
    return gap <= limit


def _nullable(type_: dict[str, Any]) -> dict[str, Any]:
    """Схема поля, которое может прийти как ``null``."""
    return {"type": [type_, "null"]}


def _object(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    """Строгая JSON-схема объекта: все поля обязательны, лишние запрещены."""
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


#: Схема ответа модели: строки таблицы, занятые позицией, и сама позиция.
SPEC_SCHEMA: dict[str, Any] = _object(
    {
        "rows": {
            "type": "array",
            "items": _object(
                {
                    "row_ids": {"type": "array", "items": {"type": "string"}},
                    "name": {"type": "string"},
                    "mark": _nullable("string"),
                    "gost": _nullable("string"),
                    "quantity": _nullable("number"),
                    "unit": _nullable("string"),
                    "note": _nullable("string"),
                    "category": {
                        "type": ["string", "null"],
                        "enum": ["equipment", "material", None],
                    },
                },
                [
                    "row_ids",
                    "name",
                    "mark",
                    "gost",
                    "quantity",
                    "unit",
                    "note",
                    "category",
                ],
            ),
        }
    },
    ["rows"],
)


class SpecRow(BaseModel):
    """Одна позиция, найденная моделью в строках таблицы."""

    row_ids: list[str] = Field(default_factory=list)
    name: str
    mark: str | None = None
    gost: str | None = None
    quantity: float | None = None
    unit: str | None = None
    note: str | None = None
    category: str | None = None


class SpecAnswer(BaseModel):
    """Ответ модели по пакету строк таблицы."""

    rows: list[SpecRow] = Field(default_factory=list)


def _row_id(number: int) -> str:
    """Идентификатор строки таблицы в пользовательском тексте: ``r3``."""
    return f"{_ROW_PREFIX}{number}"


def _row_number(row_id: str) -> int | None:
    """Номер строки по её идентификатору ``r3`` или ``None``."""
    match = re.fullmatch(rf"{_ROW_PREFIX}(\d+)", row_id.strip())
    return int(match.group(1)) if match else None


def _row_chars(number: int, cells: list[str]) -> int:
    """Длина строки пакета в пользовательском тексте, с учётом перевода строки."""
    return len(f"{_row_id(number)}: {_CELL_SEP.join(cell.strip() for cell in cells)}\n")


def _format_rows(header: list[str], rows: list[tuple[int, list[str]]]) -> str:
    """Пользовательский текст пакета строк: заголовок колонок и нумерованные строки."""
    lines = [_HEADER_LABEL + _CELL_SEP.join(cell.strip() for cell in header)]
    lines.extend(
        f"{_row_id(number)}: {_CELL_SEP.join(cell.strip() for cell in cells)}"
        for number, cells in rows
    )
    return "\n".join(lines) + "\n"


def _make_batches(
    header: list[str], rows: list[tuple[int, list[str]]], max_chars: int | None = None
) -> list[list[tuple[int, list[str]]]]:
    """Разбить строки таблицы на пакеты по длине пользовательского текста.

    Пакет закрывается, когда добавление следующей строки превысит ``max_chars``
    символов; в начало следующего пакета повторяются последние
    :data:`_OVERLAP_ROWS` строк, чтобы позиция, разорванная между пакетами,
    была видна модели целиком.

    Args:
        header: Ячейки заголовка таблицы.
        rows: Пары ``(номер строки, ячейки)`` в исходном порядке.
        max_chars: Максимум символов пользовательского текста в пакете.

    Returns:
        Список пакетов строк; пустой список строк даёт пустой список пакетов.
    """
    if max_chars is None:
        max_chars = _MAX_CHARS
    batches: list[list[tuple[int, list[str]]]] = []
    batch: list[tuple[int, list[str]]] = []
    size = len(_HEADER_LABEL) + len(_CELL_SEP.join(cell.strip() for cell in header)) + 1

    for row in rows:
        row_chars = _row_chars(row[0], row[1])
        if batch and size + row_chars > max_chars:
            batches.append(batch)
            # Новый пакет начинается с хвоста предыдущего и включает строку,
            # из-за переполнения закрывший пакет: иначе она потерялась бы из разбора.
            batch = [*batch[-_OVERLAP_ROWS:], row]
            size = (
                len(_HEADER_LABEL)
                + len(_CELL_SEP.join(cell.strip() for cell in header))
                + 1
                + sum(_row_chars(number, cells) for number, cells in batch)
            )
            continue
        batch.append(row)
        size += row_chars

    if batch:
        batches.append(batch)
    return batches


def _row_numbers(text: str) -> set[float]:
    """Числа, встречающиеся в тексте строк таблицы."""
    return {
        float(value.replace(" ", "").replace("\u00a0", "").replace(",", "."))
        for value in _NUM_RE.findall(text)
    }


def _cells_of(by_number: dict[int, list[str]], picked: list[int]) -> list[str]:
    """Ячейки строк позиции в порядке их идентификаторов."""
    return [cell for number in picked for cell in by_number[number]]


def _characteristics_of(
    table: RawTable | None, by_number: dict[int, list[str]], picked: list[int]
) -> str | None:
    """Характеристики позиции из первой её строки, где они нашлись.

    Колонки массы и поставщика берутся из строк таблицы по номерам ``picked``;
    если таблица не передана или ни в одной строке нет таких значений, результат
    равен ``None``.
    """
    if table is None:
        return None
    for number in picked:
        chars = _characteristics(table, by_number[number])
        if chars:
            return chars
    return None


@dataclass
class _Owner:
    """Принятая позиция и все её строки, включая продолжения без названия."""

    position: Position
    rows: set[int]


def _same_item(owner: _Owner, picked: list[int], row: SpecRow, table: RawTable) -> bool:
    """Общая строка с названием обязательна. Сосед с собственным номером — не продолжение."""
    position = owner.position
    if position.name.casefold() != row.name.strip().casefold():
        return False
    if position.mark and row.mark and position.mark != row.mark.strip():
        return False
    rows = owner.rows.union(picked)
    if max(rows) - min(rows) + 1 != len(rows):
        return False
    named = {n for n in rows if _cell(table.rows[n - 1], table.roles.get("name"))}
    if len(named) != 1 or not named.issubset(owner.rows.intersection(picked)):
        return False
    return not any(_cell(table.rows[n - 1], table.roles.get(role))
                   for n in rows - named for role in ("pos", "mark"))


def _overlap_unit(
    old: Position, candidate: Position, rows: dict[int, list[str]],
    table: RawTable, ctx: TableContext, result: TableResult,
) -> str | None:
    """Сверить нормализованные единицы ответов с графами исходной позиции."""
    if "pdf_unit_conflict" in old.flags:
        return None

    # Пара из одной строки сильнее единицы из строки с одним названием.
    # Не подставлять единицу из примечания, массы или размера в названии.
    qty = table.roles.get("qty")
    columns = {qty, table.roles.get("unit")}
    evidence = [[cell if i in columns else "" for i, cell in enumerate(row)]
                for row in rows.values()]
    counted = [row for row in evidence if _row_numbers(_cell(row, qty))]
    direct = _units_in_rows(table, counted)
    reported = {unit for unit in (old.unit, candidate.unit) if unit}
    paired = {p.unit for p in (old, candidate) if p.quantity is not None and p.unit}
    if len(direct) == 1 and paired == direct:
        return next(iter(direct))

    units = reported | _units_in_rows(table, evidence)
    if len(units) <= 1:
        return next(iter(reported), None)

    old.flags.append("pdf_unit_conflict")
    detail = "Разные единицы на границе пакетов PDF — " + ", ".join(sorted(units))
    old.note = _CHAR_SEP.join(part for part in (old.note, detail) if part)
    result.warnings.append(
        f"{ctx.doc_path}, с. {ctx.page}, табл. {ctx.table_no}, строки {list(rows)} — "
        f"{detail}. Проверьте единицу количества вручную."
    )
    return None


def _complete_item(
    owner: _Owner, candidate: Position, picked: list[int], table: RawTable,
    ctx: TableContext, result: TableResult,
) -> None:
    """Дополнить только проверенным количеством. Не снимать неоднозначность при повторах."""
    old = owner.position
    numbers = sorted(owner.rows.union(picked))
    rows = {n: table.rows[n - 1] for n in numbers}
    cells = [_cell(row, table.roles.get("qty")) for row in rows.values()]
    counted = [cell for cell in cells if _row_numbers(cell)]
    # Проверка всей позиции столь же строгая, как проверка отдельного ответа.
    if QTY_MIXED in old.flags or QTY_MIXED in candidate.flags or len(counted) > 1:
        if QTY_MIXED in old.flags and owner.rows.issuperset(picked):
            return
        if QTY_MIXED not in old.flags and QTY_MIXED not in candidate.flags:
            result.warnings.append(
                f"{ctx.doc_path}, с. {ctx.page}, табл. {ctx.table_no}, строки {numbers} — "
                "несколько количеств на границе пакетов"
            )
        if QTY_MIXED not in old.flags:
            old.flags.append(QTY_MIXED)
        old.quantity = None
        notes = [part for part in (old.note, candidate.note, *counted) if part]
        old.note = _CHAR_SEP.join(dict.fromkeys(notes)) or None
    elif old.quantity is not None or candidate.quantity is not None:
        unit = _overlap_unit(old, candidate, rows, table, ctx, result)
        if old.quantity is not None and old.unit == unit and "pdf_unit_conflict" not in old.flags:
            return
        if old.quantity is None:
            old.quantity = candidate.quantity
        old.unit = unit
    else:
        return
    owner.rows.update(picked)
    old.sources = [_source_ref(None, ctx, numbers[0], _cells_of(rows, numbers), ctx.ocr)]
    old.characteristics = _characteristics_of(table, rows, numbers)


def _apply_answer(
    answer: SpecAnswer,
    batch: list[tuple[int, list[str]]],
    ctx: TableContext,
    result: TableResult,
    seen: set[int],
    table: RawTable | None = None,
    owners: dict[int, _Owner] | None = None,
) -> None:
    """Перенести позиции одного ответа модели в результат разбора таблицы.

    Позиция отбрасывается, если её строки не входят в пакет, если наименование
    не встречается в тексте этих строк или если строки уже заняты другой позицией.
    Внутри пакета повтор отсеивается по seen. Между пакетами принадлежность
    строк хранится в owners, чтобы повтор той же позиции мог уточнить количество.
    Неподтверждённое количество обнуляется и снижает уверенность позиции.
    """
    by_number = dict(batch)

    for row in answer.rows:
        picked: list[int] = []
        unknown: list[str] = []
        for row_id in row.row_ids:
            number = _row_number(row_id)
            if number is None or number not in by_number:
                unknown.append(row_id)
            elif number not in picked:
                picked.append(number)

        if unknown or not picked:
            result.warnings.append(
                _LLM_UNKNOWN_ROW_WARNING.format(
                    path=ctx.doc_path,
                    page=ctx.page,
                    table=ctx.table_no,
                    name=row.name,
                    rows=_CELL_SEP.join(sorted(unknown)),
                )
            )
            continue

        picked.sort()
        if seen.intersection(picked):
            continue
        owner = None
        occupied = result.used.intersection(picked)
        if occupied:
            if owners is None or table is None:
                continue
            owner = owners[min(occupied)]
            if not occupied.issubset(owner.rows) or not _same_item(owner, picked, row, table):
                continue

        text = _CELL_SEP.join(_cells_of(by_number, picked))
        if name_similarity(row.name, text) < _MIN_SIMILARITY:
            result.dropped += 1
            result.warnings.append(
                _LLM_NAME_WARNING.format(
                    path=ctx.doc_path,
                    page=ctx.page,
                    table=ctx.table_no,
                    name=row.name,
                    rows=_CELL_SEP.join(_row_id(number) for number in picked),
                )
            )
            continue

        confidence = _confidence(ctx.ocr, _CONFIDENCE_LLM)
        quantity = row.quantity
        qty_col = table.roles.get("qty") if table is not None else None
        numbers = [_row_numbers(_cell(by_number[n], qty_col)) for n in picked]
        has_mixed = table is not None and any(n-1 in table.mixed_qty for n in picked)
        if quantity is not None and not has_mixed and (qty_col is None or
                [v for v in numbers if v] != [{quantity}]):
            result.warnings.append(f"{ctx.doc_path}, с. {ctx.page}, табл. {ctx.table_no}, "
                                   f"строки {picked} — количество модели не подтверждено графой")
            quantity = None
            confidence -= _QTY_PENALTY

        # Модель выбрала бы одно из чисел наугад: количество остаётся пустым.
        mixed = [
            number for number in picked if table is not None and number - 1 in table.mixed_qty
        ]
        notes = [row.note.strip()] if row.note and row.note.strip() else []
        if mixed and table is not None:
            quantity = None
            cells = [_cell(by_number[number], table.roles.get("qty")) for number in mixed]
            notes = [*cells, *(note for note in notes if note not in cells)]
            result.warnings.extend(
                _mixed_warning(ctx, number) for number in mixed if number not in occupied
            )

        unit = fix_unit(row.unit)
        if table is not None and unit not in _units_in_rows(table, [by_number[n] for n in picked]):
            # Модель любит переносить «кг» из шапки «Масса ед., кг» во все строки.
            unit = None

        position = _position(
            name=row.name.strip(),
            quantity=quantity,
            unit=unit,
            mark=row.mark.strip() or None if row.mark else None,
            gost=row.gost.strip() or None if row.gost else None,
            note=_CHAR_SEP.join(notes) or None,
            characteristics=_characteristics_of(table, by_number, picked),
            group=None,
            section=None,
            category=_CATEGORIES.get((row.category or "").lower()),
            source=_source_ref(None, ctx, picked[0], _cells_of(by_number, picked), ctx.ocr),
            confidence=confidence,
        )
        if mixed:
            position.flags.append(QTY_MIXED)
        if owner is None:
            result.positions.append(position)
            owner = _Owner(position, set(picked))
        else:
            _complete_item(owner, position, picked, table, ctx, result)
        accepted = owner.rows.intersection(picked)
        if owners is not None:
            for number in accepted:
                owners[number] = owner
        result.used.update(accepted)
        seen.update(accepted)


def _llm_positions(
    table: RawTable,
    ctx: TableContext,
    llm: Any,
    result: TableResult,
) -> bool:
    """Разобрать неразобранную таблицу через модель; ``False`` при её ошибке.

    Args:
        table: Неразобранная таблица листа.
        ctx: Контекст таблицы.
        llm: Клиент LLM.
        result: Результат разбора, куда добавляются позиции и предупреждения.

    Returns:
        False, если оставшиеся строки нужно разобрать правилами.
        Позиции успешных пакетов сохраняются в обоих случаях.
    """
    header = list(table.header)
    rows = [(offset + 1, list(row)) for offset, row in enumerate(table.rows)]
    system = load_prompt("common") + "\n\n" + load_prompt("pdf_spec")
    owners: dict[int, _Owner] = {}
    complete = True

    pending = deque(_make_batches(header, rows))
    while pending:
        batch = pending.popleft()
        user = _format_rows(header, batch)
        try:
            answer = llm.extract_json(system, user, SPEC_SCHEMA, SpecAnswer)
        except LLMUnavailable as error:
            result.warnings.append(
                _LLM_UNAVAILABLE_WARNING.format(
                    path=ctx.doc_path, page=ctx.page, table=ctx.table_no, error=error
                )
            )
            return False
        except (PromptTooLarge, LLMResponseError) as error:
            if isinstance(error, PromptTooLarge) and error.state.retry(pending, batch, _OVERLAP_ROWS):
                continue
            result.warnings.append(
                _LLM_ERROR_WARNING.format(
                    path=ctx.doc_path, page=ctx.page, table=ctx.table_no, error=error,
                    first=batch[0][0], last=batch[-1][0],
                )
            )
            complete = False
            continue
        finally:
            result.llm_calls += 1

        _apply_answer(answer, batch, ctx, result, set(), table, owners)

    return complete


def _rule_positions(
    table: RawTable, ctx: TableContext, base: float, *, skip: set[int] | None = None,
) -> tuple[TableResult, bool]:
    """Разобрать строки таблицы правилами.

    Строки отбрасываются, если они пустые, являются нумерацией колонок, повторяют
    заголовок или содержат не меньше двух категорий заголовка штампа. Строка, где
    заполнено только наименование (остальные ячейки пусты), — строка-группа; в
    таблице без линий она продолжает наименование предыдущей позиции, если разрыв
    до неё не больше полутора медиан разрывов, а в таблице на линиях — если видно,
    что линии разрезали одно название (:func:`~tender.extract.split_names.is_name_tail`).
    Общее название над строками с одними размерами уходит в их названия
    (:func:`~tender.extract.size_rows.size_titles`).
    Непустая, но нечисловая ячейка количества даёт позицию без количества, а её текст
    уходит в примечание.

    Args:
        table: Сырая таблица листа.
        ctx: Контекст таблицы.
        base: Уверенность позиций без учёта OCR.
        skip: Уже принятые строки модели, номера с единицы.

    Returns:
        Пара ``(результат, чистая ли таблица)``.
    """
    result = TableResult()
    header = list(table.header)
    roles = table.roles
    name_index = roles.get("name")
    qty_index = roles.get("qty")
    unit_index = roles.get("unit")
    mark_index = roles.get("mark")
    note_index = roles.get("note")

    group: str | None = None
    group_category: str | None = None
    # Текст, где назван объект строк: подпись таблицы, ниже — строка-раздел.
    site: str | None = table.caption if names_site(table.caption) else None
    parent: str | None = None  # номер раздела, подпункты которого идут сейчас
    last: Any = None
    # Название последней позиции как в таблице, пока ниже может идти его продолжение.
    open_name = ""
    data_rows = 0
    numeric = 0
    gaps = list(table.row_gaps)
    titles = size_titles(table.rows, roles)
    title_rows = set(titles.values())

    for offset, row in enumerate(table.rows):
        row_no = offset + 1
        if skip and row_no in skip:
            # Не приклеивать продолжение через позицию, уже принятую от модели.
            last, open_name = None, ""
            continue
        gap = gaps[offset] if offset < len(gaps) else None

        if _is_empty_row(row) or _is_number_row(row) or _is_header_row(row, header):
            result.dropped += 1
            open_name = ""
            continue
        if _is_stamp_row(row):
            result.dropped += 1
            open_name = ""
            continue

        name = _clean_name(_cell(row, name_index))
        qty_text = _cell(row, qty_index)
        if not name:
            if any(cell.strip() for cell in row):
                result.dropped += 1
                result.warnings.append(
                    _NO_NAME_WARNING.format(
                        path=ctx.doc_path, page=ctx.page, table=ctx.table_no, row=row_no
                    )
                )
            continue

        others = [cell for index, cell in enumerate(row) if index != name_index and cell.strip()]
        number = _cell(row, roles.get("pos"))
        if open_name and is_name_tail(table, offset, open_name):
            tail = _cell(row, name_index)
            open_name = join_lines([open_name, tail])
            last.name = _clean_name(open_name)
            if mark_tail := _cell(row, mark_index):
                field = "gost" if last.gost and not last.mark else "mark"
                setattr(last, field, join_lines([getattr(last, field) or "", mark_tail]))
            continue
        open_name = ""
        if parent is not None and number and not number.startswith(f"{parent}."):
            # Подпункты кончились, вместе с ними кончился и раздел.
            parent, group, group_category = None, None, None
        if offset in title_rows:
            continue
        title = table.rows[titles[offset]] if offset in titles else None
        # В источнике остаётся строка как в документе, а пустые графы берутся из названия.
        values = with_title_cells(row, title, roles) if title is not None else row
        raw_name = _cell(row, name_index)
        if title is not None:
            raw_name = full_name(_cell(title, name_index), raw_name)
            name = _clean_name(raw_name)
        if qty_index is not None and _is_parent_row(table, offset):
            parent = number.rstrip(".")
            group = name.strip(_GROUP_EDGES) or None
            site = name if names_site(name) else site
            group_category = _group_category(name)
            result.headings.add(row_no)
            continue
        if qty_index is not None and not others:
            # Только наименование: продолжение предыдущей позиции или строка-группа.
            if last is not None and _is_continuation(table, gap) and not is_section_title(_cell(row, name_index)):
                last.name = f"{last.name}{_NAME_SEP}{name}"
                continue
            parent = None
            group = name.strip(_GROUP_EDGES) or None
            site = name if names_site(name) else site
            group_category = _group_category(name)
            result.headings.add(row_no)
            continue

        data_rows += 1
        mixed = offset in table.mixed_qty
        if mixed:
            # Чисел несколько, и чьи они — неизвестно: любое из них было бы ложным.
            quantity, tail = None, ""
            numeric += 1
            result.warnings.append(_mixed_warning(ctx, row_no))
        else:
            quantity, tail = _quantity_of(qty_text)
        notes: list[str] = []
        unit: str | None = None
        if quantity is None:
            if qty_text:
                notes.append(qty_text)
        else:
            numeric += 1
            unit = _unit_from_tail(tail) if tail else None
            if tail and unit is None:
                notes.append(tail.strip(_TAIL_EDGES))

        unit_cell = _cell(row, unit_index)
        pairs = [] if mixed else _paired_quantity(qty_text, unit_cell)
        if pairs:
            (quantity, unit), *others_of_pair = pairs
            notes = [f"то же количество: {number:g} {name_of}" for number, name_of in others_of_pair]
        elif unit_cell:
            cell_unit = _unit_of_cell(unit_cell)
            if cell_unit is None:
                # Обрывок соседнего текста или разные единицы слитых позиций («шт м»).
                notes.append(unit_cell)
            else:
                unit = cell_unit
        if unit is None and quantity is not None:
            unit = _unit_of_header(table)
        note_cell = _cell(values, note_index).strip(_NOTE_EDGES)
        note_unit = _unit_from_note(note_cell) if note_cell else None
        if unit is None and note_unit and not _is_mass_note(table, row, note_cell):
            unit = note_unit
        elif note_cell:
            notes.append(note_cell)

        category = group_category
        mark, gost = _mark_and_gost(_cell(row, mark_index))
        if mark is not None and _is_sheet_reference(mark):
            notes.insert(0, _ASSEMBLY_NOTE)
            category = "material"
            mark = None

        position = _position(
            name=name,
            quantity=quantity,
            unit=unit,
            mark=mark,
            gost=gost,
            note=_CHAR_SEP.join(part for part in notes if part) or None,
            characteristics=_characteristics(table, values),
            group=group,
            section=group,
            category=category,
            source=_source_ref(table, ctx, row_no, row, ctx.ocr),
            confidence=_confidence(ctx.ocr, base),
        )
        position.site = site
        if _COUNTED_UNIT_RE.match(unit_cell):
            position.unit_raw = unit_cell
        if mixed:
            position.flags.append(QTY_MIXED)
        if title is not None:
            add_title_mark(position, title, roles)
        result.positions.append(position)
        result.used.add(row_no)
        last = position
        open_name = raw_name if qty_text else ""

    clean = (
        "name" in roles
        and "qty" in roles
        and data_rows > 0
        and numeric / data_rows >= _CLEAN_QTY_SHARE
    )
    return result, clean


def table_positions(table: RawTable, ctx: TableContext, llm: Any = None) -> TableResult:
    """Разобрать строки таблицы в позиции поставки и демонтажа.

    Чистая таблица (есть роли name и qty, у не меньше чем 80% строк данных числовое
    количество) разбирается только правилами, уверенность 0.6. Нечистая при
    заданном ``llm`` отдаётся модели (0.7). Без модели или для оставшихся после
    ошибки строк применяются правила с уверенностью 0.4.
    На страницах OCR уверенность умножается на 0.8.
    Таблица с подписью или названием листа про демонтаж уходит в ``dismantled``.

    Args:
        table: Сырая таблица листа.
        ctx: Контекст таблицы.
        llm: Клиент LLM; используется только для нечистых таблиц.

    Returns:
        :class:`TableResult` с позициями, демонтажем, предупреждениями и счётчиками.
    """
    result, clean = _rule_positions(table, ctx, _CONFIDENCE_CLEAN)

    if not clean:
        parsed = TableResult()
        if llm is not None and _llm_positions(table, ctx, llm, parsed):
            parsed.headings = result.headings - parsed.used
        else:
            fallback, _ = _rule_positions(table, ctx, _CONFIDENCE_UNCLEAN, skip=parsed.used)
            parsed.positions.extend(fallback.positions)
            parsed.positions.sort(key=lambda p: p.sources[0].row)
            parsed.used.update(fallback.used)
            parsed.headings = fallback.headings
            parsed.warnings.extend(fallback.warnings)
            parsed.dropped += fallback.dropped
        result = parsed

    if _is_dismantling(table.caption) or _is_dismantling(ctx.sheet_title or ""):
        result.dismantled, result.positions = result.positions, []

    return result


def _position(
    name: str,
    quantity: float | None,
    unit: str | None,
    mark: str | None,
    gost: str | None,
    note: str | None,
    characteristics: str | None,
    group: str | None,
    section: str | None,
    category: str | None,
    source: Any,
    confidence: float,
) -> Any:
    """Собрать позицию поставки с ссылкой на строку таблицы."""
    from tender.schema import Category, Position

    return Position(
        name=name,
        mark=mark,
        gost=gost,
        characteristics=characteristics,
        quantity=quantity,
        unit=unit,
        unit_raw=None,
        category=Category(category) if category else None,
        group=group,
        section=section,
        note=note,
        sources=[source],
        confidence=confidence,
    )


def page_tables(page: PageData) -> list[RawTable]:
    """Таблицы страницы: по разметке (текстовый слой или слова OCR) или из Markdown.

    Args:
        page: Страница из :func:`iter_pages`.

    Returns:
        Таблицы страницы сверху вниз; номер листа проставлен.
    """
    if page.layout is not None:
        return find_tables(page.layout)
    if page.markdown:
        return _markdown_tables(page.markdown, page.number)
    return []


def sheet_tables(doc_path: str, page: PageData, warnings: list[str]) -> list[RawTable]:
    """Таблицы страницы; ошибка разбора листа уходит в предупреждения.

    Один сложный лист не должен лишать перечень остальных листов документа.

    Args:
        doc_path: Путь документа для текста предупреждения.
        page: Страница из :func:`iter_pages`.
        warnings: Список, куда добавляется предупреждение.

    Returns:
        Таблицы страницы или пустой список, если лист не разобрался.
    """
    try:
        return page_tables(page)
    except Exception as error:  # noqa: BLE001 - ошибка одного листа не роняет документ
        warnings.append(_SHEET_ERROR_WARNING.format(path=doc_path, page=page.number, error=error))
        return []


def sheet_positions(
    table: RawTable, context: TableContext, llm: Any, warnings: list[str]
) -> TableResult:
    """Позиции таблицы; ошибка разбора строк уходит в предупреждения, как в :func:`sheet_tables`."""
    try:
        return table_positions(table, context, llm)
    except Exception as error:  # noqa: BLE001 - ошибка одного листа не роняет документ
        warnings.append(
            _SHEET_ERROR_WARNING.format(path=context.doc_path, page=context.page, error=error)
        )
        return TableResult()


def page_text(page: PageData) -> str:
    """Текст содержимого страницы без штампа: строки через перевод строки."""
    if page.layout is not None:
        return layout_text(page.layout.words)
    return page.markdown or ""


def _is_drawing(layout: PageLayout | None) -> bool:
    """True, когда лист — чертёж: он больше А4, а шифр не относит его к тексту или спецификации."""
    if layout is None or max(layout.width, layout.height) <= _TEXT_SHEET_MAX:
        return False
    return not _TEXT_CODE_RE.search(layout.sheet_code or "")


def page_context(doc_path: str, page: PageData, table_no: int) -> TableContext:
    """Контекст таблицы страницы: документ, лист, номер таблицы, шифр и OCR."""
    layout = page.layout
    return TableContext(
        doc_path=doc_path,
        page=page.number,
        table_no=table_no,
        sheet_code=layout.sheet_code if layout is not None else None,
        sheet_title=layout.sheet_title if layout is not None else None,
        ocr=page.ocr,
        drawing=_is_drawing(layout),
    )


def _page_size(path: Path, number: int) -> tuple[float, float]:
    """Размер страницы ``number`` в пунктах: pdfplumber, при неудаче pypdfium2.

    Args:
        path: Путь к файлу документа.
        number: Номер страницы, начиная с 1.

    Returns:
        Пара ``(ширина, высота)`` в пунктах.
    """
    try:
        with pdfplumber.open(str(path)) as pdf:
            page = pdf.pages[number - 1]
            return float(page.width), float(page.height)
    except Exception:  # noqa: BLE001 - размер нужен только для разметки распознавания
        pass

    try:
        import pypdfium2 as pdfium

        with pdfium.PdfDocument(str(path)) as pdf:
            page = pdf[number - 1]
            width, height = page.get_size()
            return float(width), float(height)
    except Exception:  # noqa: BLE001 - без размера разметка строится с нулевой высотой
        return 0.0, 0.0


def _ocr_page_data(
    path: Path,
    number: int,
    page: Any,
    layout: PageLayout | None = None,
) -> PageData | None:
    """Разметка страницы из ответа распознавания или ``None``, если распознавать нечего.

    По словам ответа строится разметка листа; по голому тексту отдаётся ``markdown``
    для разбора таблиц Markdown.

    Args:
        path: Путь к файлу документа.
        number: Номер страницы, начиная с 1.
        page: Ответ распознавания страницы.
        layout: Разметка текстового слоя страницы; её размер страниц берётся для
            слов распознавания.

    Returns:
        :class:`PageData` с флагом ``ocr`` или ``None``, когда в ответе нет ни слов,
        ни текста.
    """
    if page.words:
        if layout is not None:
            width, height = layout.width, layout.height
        else:
            width, height = _page_size(path, number)
        recognized = layout_from_words(
            page.words,
            number,
            width,
            height,
            ocr=True,
            h_rules=page.h_rules,
            v_rules=page.v_rules,
        )
        if layout is not None:
            # Пустые поля распознавания заполняются разметкой текстового слоя:
            # шифр, название листа и слова штампа с него не теряются.
            if not recognized.sheet_code:
                recognized.sheet_code = layout.sheet_code
            if not recognized.sheet_title:
                recognized.sheet_title = layout.sheet_title
            if not recognized.stamp_words:
                recognized.stamp_words = list(layout.stamp_words)
        return PageData(number=number, layout=recognized, ocr=True)
    if page.text.strip():
        return PageData(number=number, markdown=page.text, ocr=True)
    return None


def _markdown_tables(text: str, number: int) -> list[RawTable]:
    """Таблицы из текста распознавания с проставленным номером листа."""
    tables = markdown_tables(text)
    for table in tables:
        table.page = number
    return tables


def chosen_pages(doc: DocumentRecord) -> list[int]:
    """Номера страниц, которые разбираются.

    Документ, нужный только из-за спецификаций внутри: прочие страницы не читаются,
    а сканы читаются — что на них, до распознавания неизвестно.
    """
    if doc.jobs_only:
        return []
    numbers = range(1, max(doc.pages or 0, 0) + 1)
    if not doc.spec_pages:
        return list(numbers)
    chosen = {*doc.scan_pages, *doc.spec_pages}
    return [number for number in numbers if number in chosen]


def skipped_pages(doc: DocumentRecord, path: Path) -> Iterator[PageData]:
    """Страницы документа, которые не разбираются, но держат строки таблиц.

    Это страницы с шапкой таблицы, которые опись не признала спецификацией, и любые
    листы со строками, где есть единица и количество: у продолжения таблицы шапки
    часто нет, а вертикальную шапку опись не видит. Позиции отсюда не берутся, они
    нужны учёту строк. Лист, который не читается, пропускается молча.
    """
    read = {*doc.spec_pages, *doc.scan_pages}
    rest = [number for number in range(1, (doc.pages or 0) + 1) if number not in read]
    if not (doc.spec_pages or doc.jobs_only) or not rest:
        return
    try:
        opened = pdfplumber.open(str(path))
    except Exception:  # noqa: BLE001 - об ошибке файла скажет чтение самих спецификаций
        return
    with opened as pdf:
        for number in rest:
            page = pdf.pages[number - 1]
            try:
                layout = layout_from_pdf_page(page, number, doc.needs_encoding_fix)
            except Exception:  # noqa: BLE001 - лист и так не разбирается
                layout = None
            page.close()
            if number in doc.other_table_pages or (layout is not None and quantity_rows(layout)):
                yield PageData(number=number, layout=layout, skipped=True)


def iter_pages(
    doc: DocumentRecord,
    path: Path,
    ocr: Any = None,
    warnings: list[str] | None = None,
    stats: dict[str, int] | None = None,
) -> Any:
    """Перебрать страницы документа и отдать их данные.

    Страницы из :attr:`DocumentRecord.scan_pages` распознаются, когда задан
    ``ocr``. Без ``ocr`` такие страницы пропускаются с предупреждением. Остальные
    страницы открываются pdfplumber и разбираются в разметку листа; если содержимое
    такой страницы — картинка или чертёж (:func:`~tender.pdf.clean.page_needs_ocr`),
    она распознаётся тем же ``ocr``, а при его ошибке отдаётся разметка текстового
    слоя. Ошибка распознавания превращается в предупреждение, и перебор страниц
    продолжается.

    Args:
        doc: Запись описи документа.
        path: Путь к файлу документа.
        ocr: Клиент распознавания; ``None`` отключает распознавание сканов.
        warnings: Список, куда добавляются предупреждения.
        stats: Счётчики разбора; ключ ``pages`` растёт на каждой обработанной странице.

    Yields:
        :class:`PageData` по страницам документа.
    """
    notes = warnings if warnings is not None else []
    counters = stats if stats is not None else {}
    scans = set(doc.scan_pages)

    for number in chosen_pages(doc):
        if number in scans:
            if ocr is None:
                notes.append(
                    _SCAN_WARNING.format(path=doc.path, page=number)
                )
                continue

            try:
                page = ocr.page(path, doc.sha256, number)
            except Exception as error:  # noqa: BLE001 - распознавание не должно ронять разбор
                notes.append(
                    _OCR_ERROR_WARNING.format(path=doc.path, page=number, error=error)
                )
                continue

            data = _ocr_page_data(path, number, page)
            if data is None:
                notes.append(
                    _OCR_WARNING.format(path=doc.path, page=number)
                )
                continue
            counters["pages"] = counters.get("pages", 0) + 1
            yield data
            continue

        try:
            with pdfplumber.open(str(path)) as pdf:
                page = pdf.pages[number - 1]
                try:
                    layout = layout_from_pdf_page(page, number, doc.needs_encoding_fix)
                    # Картинка или чертёж на листе: содержимое распознаётся поверх текстового слоя.
                    need = ocr is not None and page_needs_ocr(page, layout)
                except Exception as error:  # noqa: BLE001 - ошибка одного листа не роняет документ
                    notes.append(
                        _SHEET_ERROR_WARNING.format(path=doc.path, page=number, error=error)
                    )
                    continue
        except OSError:
            notes.append(
                _NO_LAYOUT_WARNING.format(path=doc.path, page=number)
            )
            continue

        if need:
            try:
                answer = ocr.page(path, doc.sha256, number)
            except Exception as error:  # noqa: BLE001 - распознавание не должно ронять разбор
                notes.append(
                    _OCR_ERROR_WARNING.format(path=doc.path, page=number, error=error)
                )
            else:
                data = _ocr_page_data(path, number, answer, layout)
                if data is not None:
                    counters["pages"] = counters.get("pages", 0) + 1
                    yield data
                    continue

        counters["pages"] = counters.get("pages", 0) + 1
        yield PageData(number=number, layout=layout, ocr=False)


def _jobs_of(
    table: RawTable, kind: JobKind | None, doc_path: str, page: PageData, result: ExtractResult
) -> set[int]:
    """Взять работы и машины из таблицы, которая не о поставке; вернуть номера взятых строк."""
    if "name" not in table.roles or "qty" not in table.roles:
        return set()
    context = page_context(doc_path, page, None)
    try:
        parsed, _ = _rule_positions(table, context, _CONFIDENCE_CLEAN)
    except Exception as error:  # noqa: BLE001 - ошибка одного листа не роняет документ
        result.warnings.append(
            _SHEET_ERROR_WARNING.format(path=doc_path, page=page.number, error=error)
        )
        return set()
    return add_jobs(result, parsed.positions, kind)


def _lines(table: RawTable, parsed: TableResult) -> list[Line]:
    """Строки таблицы, из которых вышли позиции и заголовки, для поиска состава."""
    roles = table.roles
    titles = size_titles(table.rows, roles)
    lines: list[Line] = []
    for offset, row in enumerate(table.rows):
        row_no = offset + 1
        if row_no not in parsed.used and row_no not in parsed.headings:
            continue
        title = titles.get(offset)
        named = {roles.get("pos"), roles.get("name")}
        lines.append(
            Line(
                row=row_no,
                number=_cell(row, roles.get("pos")),
                name=_clean_name(_cell(row, roles.get("name"))),
                counted=any(char.isdigit() for char in _cell(row, roles.get("qty"))),
                filled=any(cell.strip() for index, cell in enumerate(row) if index not in named),
                heading=row_no in parsed.headings,
                title=None if title is None else title + 1,
                title_name="" if title is None else _cell(table.rows[title], roles.get("name")),
            )
        )
    return lines


def extract(
    doc: DocumentRecord,
    path: Path,
    llm: Any = None,
    ocr: Any = None,
) -> ExtractResult:
    """Разобрать документ пакета тендера на позиции поставки и демонтажа.

    Страницы перебираются :func:`iter_pages`, на каждой странице ищутся таблицы
    :func:`tender.pdf.table.find_tables`, а их строки разбираются
    :func:`table_positions`. Номер таблицы — сквозной по документу, начиная с 1.
    Если документ нужен только из-за спецификаций внутри (``spec_pages`` описи),
    читаются эти страницы и сканы, а прочие таблицы на них пропускаются.
    Страницы, пришедшие из распознавания без разметки, разбираются по таблицам
    Markdown из текста распознавания.

    Args:
        doc: Запись описи документа.
        path: Путь к файлу документа.
        llm: Клиент LLM; передаётся в разбор таблицы.
        ocr: Клиент распознавания сканированных страниц.

    Returns:
        :class:`~tender.extract.base.ExtractResult` с позициями, демонтажем,
        предупреждениями и счётчиками ``pages``, ``tables``, ``ocr_pages``,
        ``dropped`` и ``llm_calls``.
    """
    result = ExtractResult()
    stats = result.stats
    table_no = 0
    # В документе-ведомости объёмов работ материалы стоят среди работ: таблицы нужны все.
    foreign = None if doc.doc_type == _VOR_TYPE else ForeignTables()
    account = SheetAccount(doc.path)
    jobs = JobTables()
    branches = BranchReader()
    read: set[int] = set()
    pages = iter_pages(doc, path, ocr, result.warnings, stats)

    for page in heapq.merge(pages, skipped_pages(doc, path), key=lambda item: item.number):
        read.add(page.number)
        if page.skipped:
            uses = [
                TableUse(table, used=_jobs_of(table, jobs.kind(table), doc.path, page, result))
                for table in sheet_tables(doc.path, page, result.warnings)
            ]
            account.page(page.number, page.layout, uses, page.ocr)
            continue
        before = len(result.positions)
        uses: list[TableUse] = []
        for table in sheet_tables(doc.path, page, result.warnings):
            uses.append(TableUse(table))
            kind = jobs.kind(table)
            if doc.spec_pages and not is_spec_table(table):
                uses[-1].used = _jobs_of(table, kind, doc.path, page, result)
                continue
            table_no += 1
            parsed = sheet_positions(
                table, page_context(doc.path, page, table_no), llm, result.warnings
            )
            uses[-1].number, uses[-1].used = table_no, parsed.used
            set_branches(
                parsed.positions,
                branches.table(_lines(table, parsed), table_no, table.caption, page.number),
            )
            flag = foreign.flag(table, page.layout) if foreign is not None else None
            if flag is not None:
                for position in parsed.positions:
                    position.flags.append(flag)
            elif kind in _ONLY_JOBS:
                add_jobs(result, parsed.positions, kind)
                parsed.positions = []
            result.positions.extend(parsed.positions)
            result.dismantled.extend(parsed.dismantled)
            result.warnings.extend(parsed.warnings)
            stats["tables"] = stats.get("tables", 0) + 1
            stats["dropped"] = stats.get("dropped", 0) + parsed.dropped
            stats["llm_calls"] = stats.get("llm_calls", 0) + parsed.llm_calls

        from tender.pdf.alternate import node_warning
        for position in result.positions[before:]:
            for ref in position.sources:
                if warning := node_warning(ref):
                    result.warnings.append(warning)
        if page.ocr and before == len(result.positions):
            result.warnings.append(f"{doc.path}, с. {page.number} — OCR без позиций, проверить изображение")
        if page.ocr:
            stats["ocr_pages"] = stats.get("ocr_pages", 0) + 1
        account.page(page.number, page.layout, uses, page.ocr)

    account.unread([number for number in chosen_pages(doc) if number not in read])
    result.leftovers = account.result()
    take_left_jobs(result)
    return result
