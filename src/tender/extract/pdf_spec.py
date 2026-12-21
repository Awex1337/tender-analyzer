"""Разбор спецификаций и ведомостей на листах PDF: строки таблицы в позиции.

Модуль работает только на разметке страницы (:class:`~tender.pdf.table.RawTable`):
строки таблицы раскладываются по ролям колонок, строки-группы задают группу и
раздел последующих позиций, а строки штампа, нумерации колонок и повторного
заголовка отбрасываются. Обращений к LLM здесь нет: ``llm`` принимается
вызывающим кодом и будет использован позже.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from statistics import median
from typing import TYPE_CHECKING, Any

import pdfplumber
from pydantic import BaseModel, Field
from rapidfuzz import fuzz

from tender.extract.base import ExtractResult, snippet
from tender.extract.vor_formula import U, fix_unit
from tender.llm.client import LLMResponseError, LLMUnavailable, PromptTooLarge
from tender.llm.prompts import load_prompt
from tender.normalize import norm_text
from tender.pdf.clean import layout_from_pdf_page, layout_from_words, stamp_keyword_count
from tender.pdf.table import (
    RawTable,
    compact,
    detect_frames,
    find_tables,
    markdown_tables,
)

if TYPE_CHECKING:  # pragma: no cover - только для подсказок типов
    from tender.ingest.inventory import DocumentRecord
    from tender.pdf.layout import PageLayout

__all__ = [
    "PageData",
    "TableContext",
    "TableResult",
    "extract",
    "iter_pages",
    "table_positions",
]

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
_CLEAN_QTY_SHARE = 0.2

#: Минимальное число ячеек-номеров в строке, которая считается нумерацией колонок.
_MIN_NUMBER_CELLS = 3

#: Минимальное число совпадений со штампом, чтобы строка считалась штампом.
_MIN_STAMP_HITS = 2

#: Минимальное число совпадений с заголовком, чтобы строка считалась повтором.
_MIN_HEADER_HITS = 2

#: Запас по x от слов заголовка до подписи таблицы, в пунктах.
_CAPTION_X_PAD = 20.0

#: Высота полосы подписи над заголовком таблицы, в пунктах.
_CAPTION_BAND = 60.0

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

#: Текст предупреждения о недоступной модели при разборе таблицы.
_LLM_UNAVAILABLE_WARNING = (
    "{path}: стр. {page}, таблица {table} — LLM недоступен, таблица разобрана правилами: {error}"
)

#: Текст предупреждения о неразобранной модели таблицей.
_LLM_ERROR_WARNING = (
    "{path}: стр. {page}, таблица {table} — LLM не разобрал таблицу, "
    "таблица разобрана правилами: {error}"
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
    """

    doc_path: str
    page: int
    table_no: int
    sheet_code: str = ""
    sheet_title: str = ""
    ocr: bool = False


@dataclass(slots=True)
class PageData:
    """Данные одной страницы документа.

    Attributes:
        number: Номер страницы, начиная с 1.
        layout: Разметка страницы или ``None``.
        markdown: Текст распознавания или ``None``.
        ocr: True, когда страница получена распознаванием.
    """

    number: int
    layout: PageLayout | None = None
    markdown: str | None = None
    ocr: bool = False


class TableResult(BaseModel):
    """Результат разбора одной таблицы.

    Attributes:
        positions: Поставочные позиции таблицы.
        dismantled: Позиции демонтажа: не поставка, а разбор существующего.
        warnings: Предупреждения разбора.
        dropped: Число отброшенных строк.
        llm_calls: Число обращений к LLM; в этом модуле всегда 0.
    """

    positions: list[Any] = Field(default_factory=list)
    dismantled: list[Any] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    dropped: int = 0
    llm_calls: int = 0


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


def _unit_from_tail(tail: str) -> str | None:
    """Единица измерения из хвоста ячейки количества или ``None``.

    Хвост разбирается как сырое написание: из него снимаются точки и пробелы,
    применяются частные замены («мп» -> «м», «м³» -> «м3») и результат
    прогоняется через :func:`tender.extract.vor_formula.fix_unit`.
    """
    key = re.sub(r"[.\s]", "", tail.lower())
    if not key:
        return None
    return fix_unit(_UNIT_KEYS.get(key, key))


def _unit_from_note(text: str) -> str | None:
    """Единица измерения из ячейки, целиком состоящей из единицы, иначе ``None``."""
    if not _UNIT_ONLY_RE.match(text):
        return None
    return fix_unit(text)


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
    if _GOST_WORD_RE.match(value):
        return None, value.strip(_GOST_EDGES) or None
    return value, None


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
    )


def _confidence(ocr: bool, base: float = _CONFIDENCE_CLEAN) -> float:
    """Уверенность позиции: распознанные страницы дают её на :data:`_OCR_FACTOR` меньше."""
    return base * _OCR_FACTOR if ocr else base


def _is_clean(table: RawTable, data_rows: list[list[str]]) -> bool:
    """True, когда таблица разобрана уверенно: есть роли name и qty и числа в строках.

    Чистота считается по всем непустым строкам таблицы, а не только по строкам,
    дошедшим до разбора позиций: строка-группа или строка-продолжение не делает
    таблицу неразобранной.

    Args:
        table: Разобранная таблица.
        data_rows: Строки таблицы без строк-групп; используются, когда они есть.

    Returns:
        True для чистой таблицы.
    """
    if "name" not in table.roles or "qty" not in table.roles:
        return False
    rows = data_rows or [row for row in table.rows if not _is_empty_row(row)]
    if not rows:
        return False
    qty = table.roles["qty"]
    numeric = sum(1 for row in rows if _quantity_of(_cell(row, qty))[0] is not None)
    return numeric / len(rows) >= _CLEAN_QTY_SHARE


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
    header: list[str], rows: list[tuple[int, list[str]]], max_chars: int = _MAX_CHARS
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


def _fallback_positions(table: RawTable, ctx: TableContext) -> TableResult:
    """Разобрать таблицу по последним строкам, когда модель не ответила.

    Колонки берутся по ролям, а если ролей нет — по непустым ячейкам строки:
    первая становится наименованием, вторая — количеством, третья — единицей
    измерения. Так позиции не теряются, когда заголовки таблицы не распознаны.
    """
    result = TableResult()
    name_index = table.roles.get("name")
    qty_index = table.roles.get("qty")
    unit_index = table.roles.get("unit")
    mark_index = table.roles.get("mark")
    note_index = table.roles.get("note")

    for offset, row in enumerate(table.rows):
        if _is_empty_row(row) or _is_number_row(row) or _is_header_row(row, table.header):
            continue
        if _is_stamp_row(row):
            continue

        cells = [index for index, cell in enumerate(row) if cell.strip()]
        if name_index is None:
            name_index, qty_index, unit_index = cells[:3]
            mark_index = note_index = None

        name = _clean_name(_cell(row, name_index))
        if not name:
            continue

        quantity, tail = _quantity_of(_cell(row, qty_index))
        if quantity is None:
            continue

        unit = _unit_from_note(_cell(row, unit_index)) or _unit_from_tail(tail)
        mark, gost = _mark_and_gost(_cell(row, mark_index))
        note = _cell(row, note_index).strip(_NOTE_EDGES) or None

        result.positions.append(
            _position(
                name=name,
                quantity=quantity,
                unit=unit,
                mark=mark,
                gost=gost,
                note=note,
                characteristics=None,
                group=None,
                section=None,
                category=None,
                source=_source_ref(table, ctx, offset + 1, row, ctx.ocr),
                confidence=_confidence(ctx.ocr, _CONFIDENCE_UNCLEAN),
            )
        )
    return result


def _fallback_positions(table: RawTable, ctx: TableContext) -> TableResult:
    """Разобрать таблицу правилами, когда модель не ответила.

    Колонки берутся по ролям, а если ролей нет — по непустым ячейкам строки:
    первая становится наименованием, вторая — количеством, третья — единицей
    измерения. Так позиции не теряются, когда заголовки таблицы не распознаны.
    """
    result = TableResult()
    name_index = table.roles.get("name")
    qty_index = table.roles.get("qty")
    unit_index = table.roles.get("unit")
    mark_index = table.roles.get("mark")
    note_index = table.roles.get("note")

    for offset, row in enumerate(table.rows):
        if _is_empty_row(row) or _is_number_row(row) or _is_header_row(row, table.header):
            result.dropped += 1
            continue
        if _is_stamp_row(row):
            result.dropped += 1
            continue

        if name_index is None:
            filled = [index for index, cell in enumerate(row) if cell.strip()]
            name_index, qty_index, unit_index = filled[:3]
            mark_index = note_index = None

        name = _clean_name(_cell(row, name_index))
        if not name:
            result.dropped += 1
            result.warnings.append(
                _NO_NAME_WARNING.format(
                    path=ctx.doc_path, page=ctx.page, table=ctx.table_no, row=offset + 1
                )
            )
            continue

        quantity, tail = _quantity_of(_cell(row, qty_index))
        if quantity is None:
            result.dropped += 1
            continue

        unit = _unit_from_note(_cell(row, unit_index)) or _unit_from_tail(tail)
        mark, gost = _mark_and_gost(_cell(row, mark_index))
        note = _cell(row, note_index).strip(_NOTE_EDGES) or None

        result.positions.append(
            _position(
                name=name,
                quantity=quantity,
                unit=unit,
                mark=mark,
                gost=gost,
                note=note,
                characteristics=None,
                group=None,
                section=None,
                category=None,
                source=_source_ref(table, ctx, offset + 1, row, ctx.ocr),
                confidence=_confidence(ctx.ocr, _CONFIDENCE_UNCLEAN),
            )
        )
    return result


def _row_numbers(text: str) -> set[float]:
    """Числа, встречающиеся в тексте строк таблицы."""
    return {
        float(value.replace(" ", "").replace("\u00a0", "").replace(",", "."))
        for value in _NUM_RE.findall(text)
    }


def _cells_of(by_number: dict[int, list[str]], picked: list[int]) -> list[str]:
    """Ячейки строк позиции в порядке их идентификаторов."""
    return [cell for number in picked for cell in by_number[number]]


def _apply_answer(
    answer: SpecAnswer,
    batch: list[tuple[int, list[str]]],
    ctx: TableContext,
    result: TableResult,
    seen: set[int],
) -> None:
    """Перенести позиции одного ответа модели в результат разбора таблицы.

    Позиция отбрасывается, если её строки не входят в пакет, если наименование
    не встречается в тексте этих строк или если строки уже дали позицию в
    предыдущем пакете. Количество, которого нет в тексте строк, обнуляется и
    снижает уверенность позиции.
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
        if any(number in seen for number in picked):
            continue

        text = _CELL_SEP.join(_cells_of(by_number, picked))
        if fuzz.token_set_ratio(norm_text(row.name), norm_text(text)) < _MIN_SIMILARITY:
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
        if quantity is not None and quantity not in _row_numbers(text):
            quantity = None
            confidence -= _QTY_PENALTY

        result.positions.append(
            _position(
                name=row.name.strip(),
                quantity=quantity,
                unit=fix_unit(row.unit),
                mark=row.mark.strip() or None if row.mark else None,
                gost=row.gost.strip() or None if row.gost else None,
                note=row.note.strip() or None if row.note else None,
                characteristics=None,
                group=None,
                section=None,
                category=_CATEGORIES.get((row.category or "").lower()),
                source=_source_ref(None, ctx, picked[0], _cells_of(by_number, picked), ctx.ocr),
                confidence=confidence,
            )
        )
        seen.update(picked)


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
        True, если ответ модели принят, False — если таблицу нужно разобрать
        правилами.
    """
    header = list(table.header)
    rows = [(offset + 1, list(row)) for offset, row in enumerate(table.rows)]
    system = load_prompt("common") + "\n\n" + load_prompt("pdf_spec")
    seen: set[int] = set()

    for batch in _make_batches(header, rows):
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
            result.warnings.append(
                _LLM_ERROR_WARNING.format(
                    path=ctx.doc_path, page=ctx.page, table=ctx.table_no, error=error
                )
            )
            return False
        finally:
            result.llm_calls += 1

        _apply_answer(answer, batch, ctx, result, seen)

    return True


def table_positions(table: RawTable, ctx: TableContext, llm: Any = None) -> TableResult:
    """Разобрать строки таблицы в позиции поставки и демонтажа.

    Строки отбрасываются, если они пустые, являются нумерацией колонок, повторяют
    заголовок или содержат не меньше двух категорий заголовка штампа. Строка, в
    которой заполнено только наименование, задаёт группу и раздел последующих
    позиций, а в таблице без линий продолжает наименование предыдущей позиции.

    Таблица, разбор которой уверен (:func:`_is_clean`), обрабатывается только
    правилами. Неразобранная таблица при заданном ``llm`` отдаётся модели: строки
    подаются пакетами, ответ проверяется по строкам таблицы, а при ошибке модели
    таблица разбирается правилами.

    Args:
        table: Сырая таблица листа.
        ctx: Контекст таблицы.
        llm: Клиент LLM; используется только для неразобранных таблиц.

    Returns:
        :class:`TableResult` с позициями, демонтажем, предупреждениями и счётчиками.
    """
    result = TableResult()
    header = list(table.header)
    name_index = table.roles.get("name")
    qty_index = table.roles.get("qty")
    unit_index = table.roles.get("unit")
    mark_index = table.roles.get("mark")
    note_index = table.roles.get("note")

    group: str | None = None
    section: str | None = None
    category: str | None = None
    last: Any = None
    data_rows: list[list[str]] = []
    gaps = list(table.row_gaps)

    for offset, row in enumerate(table.rows):
        row_no = offset + 1
        gap = gaps[offset] if offset < len(gaps) else None

        if _is_empty_row(row) or _is_number_row(row) or _is_header_row(row, header):
            result.dropped += 1
            continue
        if _is_stamp_row(row):
            result.dropped += 1
            continue

        name = _clean_name(_cell(row, name_index))
        qty_text = _cell(row, qty_index)
        quantity, tail = _quantity_of(qty_text)
        # Признак количества — само число: «0» это количество, а пустая ячейка нет.
        has_qty = quantity is not None

        if not name and not has_qty:
            result.dropped += 1
            continue
        if not name:
            result.dropped += 1
            result.warnings.append(
                _NO_NAME_WARNING.format(
                    path=ctx.doc_path, page=ctx.page, table=ctx.table_no, row=row_no
                )
            )
            continue

        if not has_qty:
            if _is_continuation(table, gap) and last is not None:
                last.name = f"{last.name}{_NAME_SEP}{name}"
                continue
            group = name
            section = name
            category = _group_category(name)
            result.dropped += 1
            continue

        data_rows.append(row)

        note = _cell(row, note_index).strip(_NOTE_EDGES) or None
        if note is None and tail:
            note = tail.strip(_TAIL_EDGES) or None

        unit = _unit_from_note(_cell(row, unit_index))
        if unit is None:
            unit = _unit_from_tail(tail)
        if unit is None:
            unit = _unit_from_note(_cell(row, note_index))

        mark, gost = _mark_and_gost(_cell(row, mark_index))
        if mark is not None and _is_sheet_reference(mark):
            note = _ASSEMBLY_NOTE
            category = "material"
            mark = None

        position = _position(
            name=name,
            quantity=quantity,
            unit=unit,
            mark=mark,
            gost=gost,
            note=note,
            characteristics=_characteristics(table, row),
            group=group,
            section=section,
            category=category,
            source=_source_ref(table, ctx, row_no, row, ctx.ocr),
            confidence=_confidence(ctx.ocr),
        )
        result.positions.append(position)
        last = position

    if not _is_clean(table, data_rows) and llm is not None:
        parsed = TableResult()
        if _llm_positions(table, ctx, llm, parsed):
            # Позиции и отброшенные строки целиком принадлежат разбору модели:
            # счётчик правил здесь не суммируется, иначе строка считается дважды.
            result.positions = parsed.positions
            result.warnings.extend(parsed.warnings)
            result.dropped = parsed.dropped
            result.llm_calls += parsed.llm_calls
        else:
            # Модель не ответила: позиции собираются по последним строкам таблицы,
            # а предупреждение о недоступности дополняет их.
            fallback = _fallback_positions(table, ctx)
            result.positions = fallback.positions
            result.warnings = [*result.warnings, *parsed.warnings, *fallback.warnings]
            result.dropped += fallback.dropped
            result.llm_calls += parsed.llm_calls

    if _is_dismantling(table.caption) or _is_dismantling(ctx.sheet_title):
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


def _caption_of(page: Any, frame: Any) -> str:
    """Подпись таблицы: слова в полосе над заголовком в пределах x таблицы."""
    from tender.pdf.layout import group_lines

    x0, x1, header_top, _ = frame.area
    top = header_top - _CAPTION_BAND
    words = [
        word
        for word in page.words
        if word.top >= top and word.bottom <= header_top
        and word.x1 > x0 - _CAPTION_X_PAD
        and word.x0 < x1 + _CAPTION_X_PAD
    ]
    lines = [
        " ".join(word.text for word in sorted(line, key=lambda item: item.x0))
        for line in group_lines(words)
    ]
    return " ".join(piece for piece in lines if piece)


def _tables_of(page: Any) -> list[tuple[Any, str]]:
    """Таблицы листа вместе с их подписями, найденными по рамкам заголовков."""
    frames = detect_frames(page)
    return [(table, _caption_of(page, frame)) for table, frame in zip(find_tables(page), frames, strict=False)]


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


def _markdown_tables(text: str, number: int) -> list[RawTable]:
    """Таблицы из текста распознавания с проставленным номером листа."""
    tables = markdown_tables(text)
    for table in tables:
        table.page = number
    return tables


def iter_pages(
    doc: DocumentRecord,
    path: Path,
    ocr: Any = None,
    warnings: list[str] | None = None,
    stats: dict[str, int] | None = None,
) -> Any:
    """Перебрать страницы документа и отдать их данные.

    Страницы из :attr:`DocumentRecord.scan_pages` распознаются, когда задан
    ``ocr``: по словам строится разметка листа, по голому тексту отдаётся
    ``markdown`` для разбора таблиц. Без ``ocr`` такие страницы пропускаются с
    предупреждением. Ошибка распознавания тоже превращается в предупреждение, и
    перебор страниц продолжается. Остальные страницы открываются pdfplumber и
    разбираются в разметку листа.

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

    for number in range(1, max(doc.pages or 0, 0) + 1):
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

            counters["pages"] = counters.get("pages", 0) + 1
            if page.words:
                width, height = _page_size(path, number)
                yield PageData(
                    number=number,
                    layout=layout_from_words(page.words, number, width, height, ocr=True),
                    ocr=True,
                )
            elif page.text.strip():
                yield PageData(number=number, markdown=page.text, ocr=True)
            else:
                notes.append(
                    _OCR_WARNING.format(path=doc.path, page=number)
                )
            continue

        try:
            with pdfplumber.open(str(path)) as pdf:
                page = pdf.pages[number - 1]
                layout = layout_from_pdf_page(page, number, doc.needs_encoding_fix)
        except OSError:
            notes.append(
                _NO_LAYOUT_WARNING.format(path=doc.path, page=number)
            )
            continue

        counters["pages"] = counters.get("pages", 0) + 1
        yield PageData(number=number, layout=layout, ocr=False)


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

    for page in iter_pages(doc, path, ocr, result.warnings, stats):
        if page.layout is not None:
            found = _tables_of(page.layout)
            sheet_code = page.layout.sheet_code or ""
            sheet_title = page.layout.sheet_title or ""
        elif page.markdown:
            found = [
                (table, table.caption)
                for table in _markdown_tables(page.markdown, page.number)
            ]
            sheet_code = ""
            sheet_title = ""
        else:
            found = []
            sheet_code = ""
            sheet_title = ""

        ctx_base = TableContext(
            doc_path=doc.path,
            page=page.number,
            table_no=0,
            sheet_code=sheet_code,
            sheet_title=sheet_title,
            ocr=page.ocr,
        )

        for table, caption in found:
            table_no += 1
            ctx = TableContext(
                doc_path=doc.path,
                page=page.number,
                table_no=table_no,
                sheet_code=ctx_base.sheet_code,
                sheet_title=ctx_base.sheet_title,
                ocr=ctx_base.ocr,
            )
            table.caption = caption or table.caption

            parsed = table_positions(table, ctx, llm)
            result.positions.extend(parsed.positions)
            result.dismantled.extend(parsed.dismantled)
            result.warnings.extend(parsed.warnings)
            stats["tables"] = stats.get("tables", 0) + 1
            stats["dropped"] = stats.get("dropped", 0) + parsed.dropped
            stats["llm_calls"] = stats.get("llm_calls", 0) + parsed.llm_calls

        if page.ocr:
            stats["ocr_pages"] = stats.get("ocr_pages", 0) + 1

    return result
