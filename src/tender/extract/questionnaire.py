"""Разбор опросного листа (карты заказа) пакета тендера.

Опросный лист — это одна основная позиция оборудования плюс, возможно, таблицы
дополнения. Основная позиция ищется по заголовку («Карта заказа…», «Опросный
лист…»), количество — по слову «количество» на странице; если регулярных правил
не хватает, подключается LLM. Таблицы дополнения разбираются теми же правилами,
что и в :mod:`tender.extract.pdf_spec`.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel
from rapidfuzz import fuzz

from tender.llm.client import LLMClient, LLMResponseError, LLMUnavailable, PromptTooLarge
from tender.llm.prompts import load_prompt
from tender.normalize import norm_text
from tender.schema import Category, Position, SourceRef

from .base import ExtractResult
from .pdf_spec import TableContext, iter_pages, table_positions
from .vor_formula import U, fix_unit, parse_formula

__all__ = ["QUESTIONNAIRE_SCHEMA", "QuestionAnswer", "extract", "parse_heading"]

# Заголовок опросного листа: «карта заказа», «опросный лист» в любом падеже.
_HEADING_RE = re.compile(r"(?i)(карт[аы]\s+заказа|опросн[а-яё]*\s+лист[а-яё]*)")

# Префикс между заголовком и наименованием: номер, предлоги «на», «для», «заказ».
_PREFIX_RE = re.compile(
    r"(?i)^[\s:.,–—-]*(?:№\s*[\w.\-/]+\s*)?(?:(?:на|для|заказ[а-яё]*)\s+)*"
)

# Количество основной позиции: слово «количество» и ближайшее число.
_QTY_RE = re.compile(r"(?i)количеств\w*[^\d\n]{0,30}(\d+(?:[.,]\d+)?)")

# Единица измерения сразу за найденным числом; никогда не подставляется по умолчанию.
_UNIT_RE = re.compile(r"^\s*(" + U + r")\.?\b", re.IGNORECASE)

# Символы, обрезаемые по краям наименования.
_TRIM_CHARS = " .,;:–—"

# Минимальная длина наименования основной позиции.
_MIN_NAME_LEN = 3

# Максимальная длина текста страницы, отправляемого в LLM.
_MAX_LLM_CHARS = 6000

# Максимальная длина признака позиции (текст содержательных страниц).
_MAX_CHARACTERISTICS = 2000

# Минимальное сходство наименования из ответа LLM с текстом страницы (в процентах).
_MIN_NAME_SIMILARITY = 75

# Доверие к позиции: базовое значение и понижающий коэффициент для скана.
_CONFIDENCE = 0.7
_OCR_CONFIDENCE = 0.8

# Текст предупреждения, когда на странице не найдено ничего.
_NOTHING_WARNING = "опросный лист — не найдено ни наименование, ни таблица"

# Схема ответа LLM: строгий режим требует перечислить все ключи объекта.
QUESTIONNAIRE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "name": {"type": ["string", "null"]},
        "quantity": {"type": ["number", "null"]},
    },
    "required": ["name", "quantity"],
    "additionalProperties": False,
}


class QuestionAnswer(BaseModel):
    """Ответ модели по странице опросного листа."""

    name: str | None = None
    quantity: float | None = None


def parse_heading(line: str) -> str | None:
    """Вынуть наименование оборудования из строки-заголовка опросного листа.

    Ищется заголовок вида «Карта заказа…», «Опросный лист…»; наименованием
    считается остаток строки после заголовка, очищенный от номера и предлогов.
    Падеж и регистр слов документа сохраняются, заглавной делает только первую
    букву.

    Args:
        line: Строка текста страницы.

    Returns:
        Наименование основной позиции либо ``None``, если заголовка нет или
        остаток строки слишком короток и не содержит букв.
    """
    match = _HEADING_RE.search(line)
    if match is None:
        return None

    object_ = _PREFIX_RE.sub("", line[match.end() :]).strip(_TRIM_CHARS)
    if len(object_) < _MIN_NAME_LEN or not any(char.isalpha() for char in object_):
        return None
    return object_[0].upper() + object_[1:]


def _quantity_of(text: str) -> float | None:
    """Количество из слова «количество» на странице; запятая считается точкой."""
    match = _QTY_RE.search(text)
    if match is None:
        return None
    return float(match.group(1).replace(",", "."))


def _unit_after(text: str, quantity: float) -> str | None:
    """Единица измерения, написанная сразу за найденным числом, иначе ``None``."""
    number = f"{quantity:g}"
    for match in _QTY_RE.finditer(text):
        if match.group(1).replace(",", ".").replace(" ", "") != number:
            continue
        unit = _UNIT_RE.match(text[match.end() :])
        if unit is not None:
            return fix_unit(unit.group(1))
    return None


def _ask_llm(text: str, llm: LLMClient, stats: dict[str, int]) -> QuestionAnswer | None:
    """Спросить LLM про наименование и количество; ошибка даёт предупреждение в ``stats``."""
    system = load_prompt("common") + "\n\n" + load_prompt("questionnaire")
    stats["llm_calls"] = stats.get("llm_calls", 0) + 1
    try:
        return llm.extract_json(
            system, text[:_MAX_LLM_CHARS], QUESTIONNAIRE_SCHEMA, QuestionAnswer
        )
    except (LLMUnavailable, PromptTooLarge, LLMResponseError) as error:
        stats["llm_errors"] = stats.get("llm_errors", 0) + 1
        return None


def _main_position(
    doc: Any,
    page: Any,
    heading: str,
    text: str,
    llm: LLMClient | None,
    stats: dict[str, int],
) -> Position | None:
    """Собрать основную позицию опросного листа со страницы ``page``.

    Наименование берётся из заголовка; если заголовка нет, оно принимается из
    ответа LLM только при достаточном сходстве с текстом страницы. Количество
    проверяется по тексту страницы, единица измерения берётся только из текста.
    """
    name = parse_heading(heading)
    quantity = _quantity_of(text)
    answer: QuestionAnswer | None = None

    if name is None or quantity is None:
        if llm is None:
            return None
        answer = _ask_llm(text, llm, stats)
        if answer is None:
            return None
        if name is None:
            candidate = (answer.name or "").strip()
            if not candidate:
                return None
            if fuzz.token_set_ratio(norm_text(candidate), norm_text(text)) < _MIN_NAME_SIMILARITY:
                return None
            name = candidate[0].upper() + candidate[1:]
        if quantity is None and answer.quantity is not None:
            if f"{answer.quantity:g}" not in text:
                answer = None
            else:
                quantity = answer.quantity

    if name is None:
        return None

    return Position(
        name=name,
        quantity=quantity,
        unit=_unit_after(text, quantity) if quantity is not None else None,
        category=Category.EQUIPMENT,
        characteristics=text[:_MAX_CHARACTERISTICS],
        sources=[
            SourceRef(
                file=str(doc.path),
                page=page.number,
                snippet=heading,
                sheet_code=page.sheet_code,
                sheet_title=page.sheet_title,
                ocr=page.ocr,
            )
        ],
        confidence=_CONFIDENCE * (_OCR_CONFIDENCE if page.ocr else 1.0),
    )


def extract(
    doc: Any,
    path: Path,
    llm: LLMClient | None = None,
    ocr: Any = None,
) -> ExtractResult:
    """Разобрать опросный лист (карту заказа) документа ``path``.

    Args:
        doc: Запись документа в описи (нужны ``path`` и ``sheet_title``).
        path: Путь к файлу документа.
        llm: Клиент LLM или ``None``, если LLM в прогоне не используется.
        ocr: Обработчик сканов (см. :func:`tender.extract.pdf_spec.iter_pages`).

    Returns:
        :class:`tender.extract.base.ExtractResult` с основной позицией, строками
        таблиц дополнения, демонтируемым оборудованием и предупреждениями.
    """
    result = ExtractResult()
    stats = result.stats
    main: Position | None = None
    table_no = 0

    for page, text in iter_pages(doc, path, ocr, result.warnings, stats):
        for table in page.tables:
            table_no += 1
            table_result = table_positions(table, TableContext(table_no=table_no), llm)
            result.positions.extend(table_result.positions)
            result.hard_cells.extend(table_result.hard_cells)
            result.works.extend(table_result.works)
            result.machines.extend(table_result.machines)
            result.dismantled.extend(table_result.dismantled)

        if main is not None:
            continue

        heading = parse_heading(page.sheet_title or "")
        if heading is None:
            heading = next(
                (
                    parsed
                    for line in text.splitlines()
                    if (parsed := parse_heading(line)) is not None
                ),
                "",
            )
        if not heading:
            continue

        main = _main_position(doc, page, heading, text, llm, stats)

    if main is not None:
        result.positions.insert(0, main)
    elif not result.positions:
        result.warnings.append(f"{doc.path}: {_NOTHING_WARNING}")

    return result
