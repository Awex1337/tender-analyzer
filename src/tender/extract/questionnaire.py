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

from tender.llm.client import (
    LLMClient,
    LLMResponseError,
    LLMUnavailable,
    PromptTooLarge,
)
from tender.llm.prompts import load_prompt
from tender.schema import Category, Position, SourceRef

from .base import ExtractResult, LeftRow, name_similarity
from tender.pdf.layout import group_lines

from .left_rows import SheetAccount, TableUse
from .pdf_spec import chosen_pages, iter_pages, page_context, page_text, sheet_positions, sheet_tables
from .vor_formula import U, fix_unit

__all__ = ["QUESTIONNAIRE_SCHEMA", "QuestionAnswer", "extract", "parse_heading", "stamp_fallback_name"]

# Заголовок опросного листа: «карта заказа», «опросный лист» в любом падеже.
_HEADING_RE = re.compile(
    r"(?i)(карт[аы]\s+заказа|опросн[а-яё]*\s+лист[а-яё]*"
    r"|задани[а-яё]*\s+завод[а-яё]*(?:\s*[-–—]?\s*изготовител[а-яё]*)?)"
)

# Префикс между заголовком и наименованием: номер, предлоги «на», «для», «заказ».
_PREFIX_RE = re.compile(
    r"(?i)^[\s:.,–—-]*(?:№\s*[\w.\-/]+\s*)?"
    r"(?:(?:на|для|заказ[а-яё]*|изготовлени[а-яё]*|поставк[а-яё]*)\s+)*"
)

# Числа текста страницы для проверки ответа LLM.
_NUM_RE = re.compile(r"\d+(?:[ \u00a0]\d{3})*(?:[.,]\d+)?")

# Количество основной позиции: «количество» или «объём заказа» и ближайшее число.
_QTY_RE = re.compile(r"(?i)(?:количеств\w*|объ[её]м\s+заказа)[^\d\n]{0,30}(\d+(?:[.,]\d+)?)")

# Единица измерения сразу за найденным числом; никогда не подставляется по умолчанию.
_UNIT_RE = re.compile(r"^\s*(" + U + r")\.?\b", re.IGNORECASE)

# Символы, обрезаемые по краям наименования.
_TRIM_CHARS = " .,;:–—"

# Минимальная длина наименования основной позиции.
_MIN_NAME_LEN = 3

# Максимальная длина текста страницы, отправляемого в LLM.
_MAX_LLM_CHARS = 6000
_LIMIT = "Превышен лимит модели для опросного листа"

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


def _normalize_subject(subject: str) -> str | None:
    """Нормализовать наименование: обрезать префиксы и мусор, заглавная первая буква."""
    cleaned = _PREFIX_RE.sub("", subject).strip(_TRIM_CHARS)
    if len(cleaned) < _MIN_NAME_LEN or not any(char.isalpha() for char in cleaned):
        return None
    return cleaned[0].upper() + cleaned[1:]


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

    return _normalize_subject(line[match.end() :])


def _heading_line(lines: list[str]) -> str | None:
    """Найти строку-заголовок и вернуть её как есть или с наименованием со следующей строки.

    Если строка соответствует заголовку, но не содержит наименования, берётся
    следующая непустая строка. Возвращается исходная строка (для сниппета) или
    строка с добавленным наименованием.
    """
    for i, line in enumerate(lines):
        if _HEADING_RE.search(line):
            # Попробовать распарсить как есть.
            parsed = parse_heading(line)
            if parsed is not None:
                return line
            
            # Наименование на следующей непустой строке.
            for j in range(i + 1, len(lines)):
                next_line = lines[j].strip()
                if next_line:
                    subject = _normalize_subject(next_line)
                    if subject is not None:
                        # Вернуть строку с добавленным наименованием через двоеточие
                        # для совместимости с parse_heading.
                        return f"{line} {next_line}"
            # Заголовок есть, но наименования нет нигде.
            return None
    
    return None


def _numbers(text: str) -> set[float]:
    """Числа текста: разряды через пробел склеиваются, запятая — точка."""
    return {
        float(value.replace(" ", "").replace("\u00a0", "").replace(",", "."))
        for value in _NUM_RE.findall(text)
    }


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


def _ask_llm(
    text: str,
    llm: LLMClient,
    stats: dict[str, int],
    warnings: list[str],
    doc_path: Any,
    page: int,
    unresolved: list[LeftRow],
) -> QuestionAnswer | None:
    """Спросить LLM про наименование и количество; ошибка даёт предупреждение разбора."""
    system = load_prompt("common") + "\n\n" + load_prompt("questionnaire")
    stats["llm_calls"] = stats.get("llm_calls", 0) + 1
    try:
        return llm.extract_json(
            system, text[:_MAX_LLM_CHARS], QUESTIONNAIRE_SCHEMA, QuestionAnswer
        )
    except (LLMUnavailable, PromptTooLarge, LLMResponseError) as exc:
        stats["llm_errors"] = stats.get("llm_errors", 0) + 1
        warnings.append(f"{doc_path}: опросный лист — LLM: {exc}")
        if isinstance(exc, PromptTooLarge) and not any(r.page == page and r.reason == _LIMIT for r in unresolved):
            unresolved.append(LeftRow(text=text, file=str(doc_path), page=page, reason=_LIMIT))
        return None


_STAMP_NAME_RE = re.compile(r"(?i)(карт[аы]\s+заказа|опросн[а-яё]*\s+лист[а-яё]*)")

#: Шифр в штампе: токен с дефисом, буквами и цифрами.
_STAMP_CODE_RE = re.compile(r"[0-9A-Za-zА-Яа-яЁё]+-[0-9A-Za-zА-Яа-яЁё]+")


def stamp_fallback_name(page: Any) -> str | None:
    """Найти наименование в строках штампа по ключевым словам «карта заказа»/«опросный лист».

    Ищется строка штампа, содержащая «карта заказа» или «опросный лист» (но не
    «задание заводу»). Из этой строки извлекается шифр (токен с дефисом).

    Args:
        page: Страница с разметкой (``page.layout`` может быть ``None``).

    Returns:
        Найденный шифр или ``None``.
    """
    layout = page.layout if page is not None else None
    if layout is None:
        return None
    stamp_words = layout.stamp_words
    if not stamp_words:
        return None
    for line in group_lines(stamp_words):
        text = " ".join(word.text for word in line)
        if not _STAMP_NAME_RE.search(text):
            continue
        if re.search(r"(?i)задани[а-яё]*\s+завод", text):
            continue
        codes = _STAMP_CODE_RE.findall(text)
        if codes:
            return codes[-1]
    return None


def _snippet_of(heading_line: str | None, text: str, name: str) -> str:
    """Сниппет основной позиции: строка-заголовок, иначе первая строка текста, иначе имя."""
    if heading_line:
        return heading_line
    first = next((line.strip() for line in text.splitlines() if line.strip()), "")
    return first or name


def _main_position(
    doc: Any,
    page: Any,
    heading_line: str | None,
    text: str,
    llm: LLMClient | None,
    stats: dict[str, int],
    warnings: list[str],
    unresolved: list[LeftRow],
) -> Position | None:
    """Собрать основную позицию опросного листа со страницы ``page``.

    Наименование берётся из строки-заголовка; если заголовка нет, оно принимается
    из ответа LLM только при достаточном сходстве с текстом страницы. Количество
    проверяется по тексту страницы, единица измерения берётся только из текста.
    Позиция теряется только когда нет наименования: найденное наименование без
    количества остаётся в результате с ``quantity=None``.

    Args:
        heading_line: Исходная строка-заголовок (сниппет) или ``None``.
        warnings: Список предупреждений разбора, куда попадает ошибка LLM.
    """
    name = parse_heading(heading_line) if heading_line else None
    quantity = _quantity_of(text)

    if name is None or quantity is None:
        answer = (_ask_llm(text, llm, stats, warnings, doc.path, page.number, unresolved)
                  if llm is not None else None)
        if answer is not None:
            if name is None:
                candidate = (answer.name or "").strip()
                if not candidate:
                    return None
                if name_similarity(candidate, text) < _MIN_NAME_SIMILARITY:
                    return None
                name = candidate[0].upper() + candidate[1:]
            if quantity is None and answer.quantity is not None:
                if answer.quantity in _numbers(text):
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
                snippet=_snippet_of(heading_line, text, name)[:300],
                sheet_code=page.layout.sheet_code if page.layout is not None else None,
                sheet_title=page.layout.sheet_title if page.layout is not None else None,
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
    pages: list[tuple[Any, str]] = []
    account = SheetAccount(doc.path)

    for page in iter_pages(doc, path, ocr, result.warnings, stats):
        text = page_text(page)
        pages.append((page, text))
        uses: list[TableUse] = []
        for table in sheet_tables(doc.path, page, result.warnings):
            table_no += 1
            parsed = sheet_positions(
                table, page_context(doc.path, page, table_no), llm, result.warnings
            )
            uses.append(TableUse(table, table_no, parsed.used))
            result.positions.extend(parsed.positions)
            result.dismantled.extend(parsed.dismantled)
            result.warnings.extend(parsed.warnings)
            stats["tables"] = stats.get("tables", 0) + 1
            stats["dropped"] = stats.get("dropped", 0) + parsed.dropped
            stats["llm_calls"] = stats.get("llm_calls", 0) + parsed.llm_calls
        if page.ocr:
            stats["ocr_pages"] = stats.get("ocr_pages", 0) + 1
        account.page(page.number, page.layout, uses, page.ocr)

    read = {page.number for page, _ in pages}
    account.unread([number for number in chosen_pages(doc) if number not in read])
    result.leftovers = account.result()

    # Заголовок: сначала название листа, потом строки содержимого сверху вниз.
    for page, text in pages:
        title = page.layout.sheet_title if page.layout is not None else None
        heading_line = title if title and parse_heading(title) else None
        if heading_line is None:
            lines = text.splitlines()
            heading_line = _heading_line(lines)
        if heading_line is not None:
            main = _main_position(doc, page, heading_line, text, llm, stats, result.warnings, result.leftovers.rows)
            if main is not None:
                break

    # Заголовка нет во всём документе: наименование ищет модель по первой странице с текстом.
    if main is None and llm is not None:
        first = next(((page, text) for page, text in pages if text.strip()), None)
        if first is not None:
            main = _main_position(doc, first[0], None, first[1], llm, stats, result.warnings, result.leftovers.rows)

    # Fallback: ищем «карта заказа»/«опросный лист» в штампе.
    if main is None:
        for page, text in pages:
            name = stamp_fallback_name(page)
            if name is not None:
                main = Position(
                    name=name,
                    quantity=None,
                    unit=None,
                    category=Category.EQUIPMENT,
                    characteristics=text[:_MAX_CHARACTERISTICS],
                    sources=[
                        SourceRef(
                            file=str(doc.path),
                            page=page.number,
                            snippet=name[:300],
                            sheet_code=page.layout.sheet_code if page.layout is not None else None,
                            sheet_title=page.layout.sheet_title if page.layout is not None else None,
                            ocr=page.ocr,
                        )
                    ],
                    confidence=_CONFIDENCE * (_OCR_CONFIDENCE if page.ocr else 1.0),
                )
                break

    if main is not None:
        result.positions.insert(0, main)
    elif not result.positions:
        result.warnings.append(f"{doc.path}: {_NOTHING_WARNING}")

    return result
