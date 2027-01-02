"""Разбор текстовой части технического задания (.docx) на куски для LLM.

Модуль работает только с абзацами документа (``Document(path).paragraphs``),
то есть с текстом вне таблиц. Табличные части разбираются другими модулями.

Первая половина: анализ абзацев (заголовки, пункты списков, кандидаты на
поставку) и сборка контекстных кусков. Позиции из кусков извлекает LLM во
второй половине; здесь ``extract`` только строит куски и считает их число.
"""

from __future__ import annotations

from collections import deque
import math
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from docx import Document
from pydantic import BaseModel, Field
from rapidfuzz import fuzz

from tender.extract.base import ExtractResult, LeftRow, name_similarity
from tender.ingest.inventory import DocumentRecord
from tender.llm.client import (
    LLMResponseError,
    LLMUnavailable,
    PromptTooLarge,
)
from tender.llm.prompts import load_prompt
from tender.normalize import norm_text
from tender.schema import Position, SourceRef

from .vor_formula import fix_unit

__all__ = [
    "TZ_TEXT_SCHEMA",
    "Chunk",
    "TzAnswer",
    "TzItemsAnswer",
    "TzPos",
    "build_chunks",
    "drop_table_duplicates",
    "extract",
    "is_candidate",
    "is_heading",
    "is_list_item",
    "make_batches",
]

# Признаки заголовка: имя стиля и нумерованный текст вида «1.2.3 Наименование».
_HEADING_STYLES = ("Heading", "Заголовок")
_HEADING_TEXT = re.compile(r"^\d+(?:\.\d+)*\.?\s+\S")

# Признаки пункта списка: имя стиля и маркеры в начале строки.
_LIST_STYLES = ("List", "Список")
_LIST_TEXT = (
    re.compile(r"^[-–—•·*]\s"),
    re.compile(r"^\d+[).]\s"),
    re.compile(r"^[а-я]\)\s"),
)

# Кандидат на поставку: слова-признаки или количество с единицей измерения.
_CANDIDATE_TEXT = re.compile(
    r"(?i)(постав|зип|запасн|комплект|в составе|в количестве|предусмотреть|входит|входят"
    r"|\d+\s*(?:шт|компл|ед)\b)"
)
_NOT_CANDIDATE_TEXT = re.compile(r"(?i)(не\s+требуется|не\s+предусматр)")

# Ограничения куска: число абзацев, символов и длина текста после склейки.
_MAX_PARAGRAPHS = 40
_MAX_CHARS = 4000
_MAX_TEXT = 6000

# Ограничения пакета для LLM: суммарная длина пользовательского текста.
_MAX_BATCH_CHARS = 8000

# Минимальное сходство наименования позиции с текстом куска (в процентах).
_MIN_SIMILARITY = 75

# Порог сходства наименований при отсеве дублей табличного разбора.
_DUP_THRESHOLD = 85

# Значение confidence для позиций, найденных моделью.
_CONFIDENCE = 0.6

# Штраф к confidence, когда количество не подтверждается текстом куска.
_QTY_PENALTY = 0.2

# Максимальная длина сниппета в ``SourceRef``.
_SNIPPET_LIMIT = 300

# Число, записанное в тексте куска: пробелы внутри разрядов и запятая-разделитель.
_NUMBER_RE = re.compile(r"\d+(?:[ \u00a0]\d{3})*(?:[.,]\d+)?")

# Признак поставки заказчика: только при нём ``customer_supplied`` сохраняется.
_CUSTOMER_RE = re.compile(r"(?i)заказчик|давальч")

# Наименования, которые на самом деле являются работами или услугами.
_WORK_STEMS = (
    "монтаж",
    "демонтаж",
    "прокладк",
    "установк",
    "укладк",
    "наладк",
    "пусконаладк",
    "испытан",
    "проверк",
    "обучен",
    "разработк",
    "выполнен",
)

# Разделитель блоков кусков в пользовательском сообщении.
_BLOCK_SEPARATOR = "\n\n"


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


# Схема ответа: строгий режим требует перечислить все ключи объекта.
TZ_TEXT_SCHEMA: dict[str, Any] = _object(
    {
        "items": {
            "type": "array",
            "items": _object(
                {
                    "chunk_id": {"type": "string"},
                    "positions": {
                        "type": "array",
                        "items": _object(
                            {
                                "name": {"type": "string"},
                                "mark": _nullable("string"),
                                "quantity": _nullable("number"),
                                "unit": _nullable("string"),
                                "customer_supplied": {"type": "boolean"},
                            },
                            ["name", "mark", "quantity", "unit", "customer_supplied"],
                        ),
                    },
                },
                ["chunk_id", "positions"],
            ),
        }
    },
    ["items"],
)


class Chunk(BaseModel):
    """Контекстный кусок текста ТЗ: заголовок раздела и абзацы вокруг кандидата."""

    id: str
    section: str | None = None
    text: str
    first_par: int
    par_range: tuple[int, int]


class TzPos(BaseModel):
    """Одна позиция поставки, найденная моделью в куске текста ТЗ."""

    name: str
    mark: str | None = None
    quantity: float | None = None
    unit: str | None = None
    customer_supplied: bool = False


class TzAnswer(BaseModel):
    """Ответ модели по одному куску текста."""

    chunk_id: str
    positions: list[TzPos] = Field(default_factory=list)


class TzItemsAnswer(BaseModel):
    """Ответ модели по пакету кусков текста."""

    items: list[TzAnswer] = Field(default_factory=list)


def _style_name(par: Any) -> str:
    """Имя стиля абзаца; пустая строка, если стиль не определён."""
    try:
        style = par.style
    except Exception:  # noqa: BLE001 - стиль может отсутствовать в битом файле
        return ""
    # Стиль может прийти и строкой (заглушки тестов, упрощённые модели).
    if isinstance(style, str):
        return style
    name = getattr(style, "name", None)
    return name if isinstance(name, str) else ""


def _has_numbering(par: Any) -> bool:
    """Есть ли у абзаца прямое задание нумерации (``pPr.numPr`` в XML)."""
    try:
        ppr = par._p.pPr
    except Exception:  # noqa: BLE001 - структура XML может отличаться
        return False
    return ppr is not None and getattr(ppr, "numPr", None) is not None


def is_heading(par: Any) -> bool:
    """Является ли абзац заголовком: стиль «Heading»/«Заголовок» или нумерация.

    Нумерованный текст («1.2.3 Наименование») считается заголовком, только если
    он короткий (не длиннее 150 символов) и не заканчивается точкой с запятой.
    """
    text = (par.text or "").strip()
    if not text:
        return False

    name = _style_name(par)
    if name.startswith(_HEADING_STYLES):
        return True

    if len(text) <= 150 and not text.endswith(";"):
        return bool(_HEADING_TEXT.match(text))
    return False


def is_list_item(par: Any) -> bool:
    """Является ли абзац пунктом списка: нумерация Word, стиль или маркер."""
    text = (par.text or "").strip()
    if not text:
        return False

    if _has_numbering(par):
        return True

    name = _style_name(par)
    if any(marker in name for marker in _LIST_STYLES):
        return True

    return any(pattern.match(text) for pattern in _LIST_TEXT)


def is_candidate(text: str) -> bool:
    """Похож ли текст абзаца на упоминание поставки оборудования или материалов.

    Отрицательные формулировки («не требуется», «не предусматривается») отсеиваются,
    даже если содержат признаки поставки.
    """
    stripped = (text or "").strip()
    if not stripped:
        return False
    if _NOT_CANDIDATE_TEXT.search(stripped):
        return False
    return bool(_CANDIDATE_TEXT.search(stripped))


def _is_empty(par: Any) -> bool:
    """Пустой ли абзац (пробелы и переносы строк не считаются текстом)."""
    return not (par.text or "").strip()


def _join(paragraphs: Iterable[Any], section: str | None = None) -> str:
    """Склеить заголовок раздела и непустые абзацы через перевод строки.

    Заголовок не дублируется, если он уже является первым абзацем куска. Итоговый
    текст обрезается до ``_MAX_TEXT`` символов.
    """
    lines = [(par.text or "").strip() for par in paragraphs]
    lines = [line for line in lines if line]
    if section and (not lines or lines[0] != section):
        lines.insert(0, section)
    text = "\n".join(lines)
    return text[:_MAX_TEXT]


def _window(
    paragraphs: list[Any], index: int
) -> tuple[int, int] | None:
    """Границы окна вокруг кандидата ``index``: один абзац до и после.

    Пустые абзацы при поиске соседей пропускаются, а заголовок раздела в окно
    не включается: он попадает в текст куска отдельно как ``section``.
    Возвращается пара ``(первый, последний)`` включительно или ``None``, если
    кандидат не найден.
    """
    if index >= len(paragraphs) or not is_candidate(paragraphs[index].text or ""):
        return None

    start = index
    for step in range(index - 1, -1, -1):
        if _is_empty(paragraphs[step]):
            continue
        if is_heading(paragraphs[step]):
            break
        start = step
        break

    end = index
    for step in range(index + 1, len(paragraphs)):
        if _is_empty(paragraphs[step]):
            continue
        if is_heading(paragraphs[step]):
            break
        end = step
        break

    return start, end


def _list_tail(paragraphs: list[Any], index: int) -> int:
    """Номер последнего абзаца списка, идущего после кандидата с двоеточием.

    Список читается до первого не-пункта или заголовка, не более ``_MAX_PARAGRAPHS``
    абзацев и ``_MAX_CHARS`` символов суммарно.
    """
    if not (paragraphs[index].text or "").strip().endswith(":"):
        return index

    last = index
    chars = len(paragraphs[index].text or "")
    for step in range(index + 1, len(paragraphs)):
        if step - index > _MAX_PARAGRAPHS:
            break
        par = paragraphs[step]
        if is_heading(par) or not is_list_item(par):
            break
        chars += len(par.text or "")
        if chars > _MAX_CHARS:
            break
        last = step
    return last


def _merge(
    pieces: list[tuple[int, int, str | None, int]],
) -> list[tuple[int, int, str | None, int]]:
    """Склеить пересекающиеся и соседние куски одного раздела.

    Куски разных разделов не склеиваются, даже если их границы соседние. Четвёртый
    элемент — номер первого абзаца-кандидата куска (индекс с 0).
    """
    merged: list[tuple[int, int, str | None, int]] = []
    for start, end, section, candidate in sorted(pieces):
        if merged:
            prev_start, prev_end, prev_section, prev_candidate = merged[-1]
            if prev_section == section and start <= prev_end + 1:
                merged[-1] = (
                    prev_start,
                    max(prev_end, end),
                    prev_section,
                    min(prev_candidate, candidate),
                )
                continue
        merged.append((start, end, section, candidate))
    return merged


def build_chunks(paragraphs: list[Any]) -> list[Chunk]:
    """Собрать контекстные куски из абзацев документа.

    Кусок — это заголовок раздела, один абзац до кандидата, сам кандидат и один
    абзац после; для кандидата, заканчивающегося двоеточием, добавляются пункты
    списка. Пересекающиеся и соседние куски одного раздела объединяются.

    Args:
        paragraphs: Абзацы документа в порядке следования.

    Returns:
        Куски с идентификаторами ``c1``, ``c2`` и далее по порядку.
    """
    pieces: list[tuple[int, int, str | None, int]] = []
    section: str | None = None

    for index, par in enumerate(paragraphs):
        if is_heading(par):
            section = (par.text or "").strip()
            continue

        bounds = _window(paragraphs, index)
        if bounds is None:
            continue

        start, end = bounds
        end = max(end, _list_tail(paragraphs, index))
        pieces.append((start, end, section, index))

    chunks: list[Chunk] = []
    for number, (start, end, section, candidate) in enumerate(_merge(pieces), start=1):
        chunks.append(
            Chunk(
                id=f"c{number}",
                section=section,
                text=_join(paragraphs[start : end + 1], section),
                first_par=candidate + 1,
                par_range=(start + 1, end + 1),
            )
        )
    return chunks


def format_chunk(chunk: Chunk) -> str:
    """Блок одного куска в пользовательском сообщении: ``c<номер>: <текст>``."""
    return f"{chunk.id}: {chunk.text}"


def make_batches(chunks: list[Chunk], max_chars: int = _MAX_BATCH_CHARS) -> list[list[Chunk]]:
    """Разбить куски на пакеты с суммарной длиной пользовательского текста.

    Пакет закрывается, когда добавление следующего куска превысит ``max_chars``
    символов. Один кусок длиннее ``max_chars`` образует отдельный пакет.

    Args:
        chunks: Куски в исходном порядке.
        max_chars: Максимум символов пользовательского текста в пакете.

    Returns:
        Список пакетов кусков; пустой список кусков даёт пустой список пакетов.
    """
    batches: list[list[Chunk]] = []
    batch: list[Chunk] = []
    size = 0

    for chunk in chunks:
        chunk_chars = len(format_chunk(chunk))
        if batch and size + chunk_chars > max_chars:
            batches.append(batch)
            batch = []
            size = 0
        batch.append(chunk)
        size += chunk_chars

    if batch:
        batches.append(batch)
    return batches


def _numbers(text: str) -> set[float]:
    """Числа из текста куска как float."""
    result = set()
    for match in _NUMBER_RE.finditer(text):
        cleaned = match.group(0).replace(" ", "").replace("\xa0", "").replace(",", ".")
        try:
            result.add(float(cleaned))
        except ValueError:
            pass
    return result


def _is_work_name(name: str) -> bool:
    """Начинается ли наименование с признака работы («монтаж», «пусконаладка»...)."""
    lowered = (name or "").strip().casefold()
    return any(lowered.startswith(stem) for stem in _WORK_STEMS)


def _to_position(pos: TzPos, chunk: Chunk, doc: DocumentRecord) -> Position:
    """Собрать :class:`tender.schema.Position` из ответа модели по куску."""
    return Position(
        name=pos.name,
        mark=pos.mark,
        quantity=pos.quantity,
        unit=fix_unit(pos.unit),
        category=None,
        customer_supplied=pos.customer_supplied,
        section=chunk.section,
        sources=[
            SourceRef(
                file=doc.path,
                row=chunk.first_par,
                snippet=chunk.text[:_SNIPPET_LIMIT],
            )
        ],
        confidence=_CONFIDENCE,
    )


def _apply_answer(
    answer: TzAnswer,
    batch: list[Chunk],
    doc: DocumentRecord,
    positions: list[Position],
    stats: dict[str, int],
    warnings: list[str],
) -> None:
    """Перенести позиции одного ответа в результат разбора с проверками."""
    by_id = {chunk.id: chunk for chunk in batch}
    chunk = by_id.get(answer.chunk_id)
    if chunk is None:
        warnings.append(
            f"{doc.path}: LLM вернул неизвестный кусок {answer.chunk_id}, ответ отброшен"
        )
        return

    numbers = _numbers(chunk.text)
    customer_ok = bool(_CUSTOMER_RE.search(chunk.text))

    for pos in answer.positions:
        if _is_work_name(pos.name):
            stats["dropped"] += 1
            warnings.append(
                f"{doc.path}: кусок {answer.chunk_id}: «{pos.name}» — работа или услуга, отброшена"
            )
            continue

        if name_similarity(pos.name, chunk.text) < _MIN_SIMILARITY:
            stats["dropped"] += 1
            warnings.append(
                f"{doc.path}: кусок {answer.chunk_id}: позиция «{pos.name}» "
                "не найдена в тексте куска, отброшена"
            )
            continue

        quantity = pos.quantity
        confidence = _CONFIDENCE
        if quantity is None or not any(math.isclose(quantity, num, rel_tol=1e-9) for num in numbers):
            quantity = None
            confidence -= _QTY_PENALTY

        customer_supplied = pos.customer_supplied and customer_ok
        if pos.customer_supplied and not customer_supplied:
            warnings.append(
                f"{doc.path}: кусок {answer.chunk_id}: «{pos.name}» — признак поставки "
                "заказчика в тексте куска не найден, флаг сброшен"
            )

        position = _to_position(pos, chunk, doc)
        position.quantity = quantity
        position.confidence = confidence
        position.customer_supplied = customer_supplied
        positions.append(position)


def _extract_positions(
    chunks: list[Chunk], doc: DocumentRecord, llm: Any, stats: dict[str, int], warnings: list[str],
    unresolved: list[LeftRow],
) -> list[Position]:
    """Отправить куски в LLM пакетами и собрать проверенные позиции."""
    positions: list[Position] = []
    system = load_prompt("common") + "\n\n" + load_prompt("tz_text")

    pending = deque(make_batches(chunks))
    while pending:
        batch = pending.popleft()
        user = _BLOCK_SEPARATOR.join(format_chunk(chunk) for chunk in batch)
        try:
            answer = llm.extract_json(system, user, TZ_TEXT_SCHEMA, TzItemsAnswer)
        except (LLMUnavailable, PromptTooLarge, LLMResponseError) as error:
            if isinstance(error, PromptTooLarge):
                if error.state.retry(pending, batch):
                    continue
                unresolved.extend(LeftRow(text=c.text, file=str(doc.path), row=c.first_par,
                                          reason="Превышен лимит модели для фрагмента текста")
                                  for c in batch)
            warnings.append(f"{doc.path}: LLM не разобрал куски текста ТЗ: {error}")
            continue
        finally:
            stats["llm_calls"] += 1

        for item in answer.items:
            _apply_answer(item, batch, doc, positions, stats, warnings)

    return positions


def drop_table_duplicates(
    text_positions: list[Position],
    table_positions: list[Position],
    threshold: int = _DUP_THRESHOLD,
) -> list[Position]:
    """Отбросить позиции текстового разбора, дублирующиеся с табличными.

    Сравниваются только позиции одного документа: у табличной позиции берутся
    ``sources[0].file`` и наименование. Позиция текстового разбора отбрасывается,
    если её наименование сходится с любым табличным не меньше чем на ``threshold``.

    Args:
        text_positions: Позиции, найденные в текстовой части ТЗ.
        table_positions: Позиции, найденные в табличной части того же документа.
        threshold: Минимальное сходство наименований в процентах.

    Returns:
        Список позиций текстового разбора без дублей.
    """
    table_names: dict[str, list[str]] = {}
    for position in table_positions:
        if not position.sources:
            continue
        table_names.setdefault(position.sources[0].file, []).append(position.name)

    kept: list[Position] = []
    for position in text_positions:
        file = position.sources[0].file if position.sources else ""
        names = table_names.get(file, [])
        if any(
            fuzz.token_set_ratio(norm_text(position.name), norm_text(name)) >= threshold
            for name in names
        ):
            continue
        kept.append(position)
    return kept


def extract(
    doc: DocumentRecord, path: Path, llm: Any = None
) -> ExtractResult:
    """Разобрать текстовую часть ТЗ: собрать куски и извлечь позиции через LLM.

    Без LLM позиции не извлекаются: возвращаются пустой список позиций и число
    собранных кусков в ``stats['candidates']``. С клиентом LLM каждый пакет
    кусков отправляется в модель, а ответы проверяются по тексту куска.

    Args:
        doc: Запись описи документа.
        path: Путь к файлу ``.docx``.
        llm: Клиент LLM или ``None``, если LLM в прогоне не используется.

    Returns:
        Результат разбора с позициями и ``stats``: ``candidates``, ``llm_calls``,
        ``dropped``.
    """
    paragraphs = Document(str(path)).paragraphs
    chunks = build_chunks(paragraphs)

    stats = {"candidates": len(chunks), "llm_calls": 0, "dropped": 0}

    result = ExtractResult(stats=stats)
    if llm is not None and chunks:
        result.positions = _extract_positions(
            chunks, doc, llm, result.stats, result.warnings, result.leftovers.rows
        )
    return result
