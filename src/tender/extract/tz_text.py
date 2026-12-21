"""Разбор текстовой части технического задания (.docx) на куски для LLM.

Модуль работает только с абзацами документа (``Document(path).paragraphs``),
то есть с текстом вне таблиц. Табличные части разбираются другими модулями.

Первая половина: анализ абзацев (заголовки, пункты списков, кандидаты на
поставку) и сборка контекстных кусков. Позиции из кусков извлекает LLM во
второй половине; здесь ``extract`` только строит куски и считает их число.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterable

from docx import Document
from pydantic import BaseModel, Field

from tender.extract.base import ExtractResult
from tender.ingest.inventory import DocumentRecord

__all__ = [
    "Chunk",
    "build_chunks",
    "extract",
    "is_candidate",
    "is_heading",
    "is_list_item",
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


class Chunk(BaseModel):
    """Контекстный кусок текста ТЗ: заголовок раздела и абзацы вокруг кандидата."""

    id: str
    section: str | None = None
    text: str
    first_par: int
    par_range: tuple[int, int]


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
    pieces: list[tuple[int, int, str | None]],
) -> list[tuple[int, int, str | None]]:
    """Склеить пересекающиеся и соседние куски одного раздела.

    Куски разных разделов не склеиваются, даже если их границы соседние.
    """
    merged: list[tuple[int, int, str | None]] = []
    for start, end, section in sorted(pieces):
        if merged:
            prev_start, prev_end, prev_section = merged[-1]
            if prev_section == section and start <= prev_end + 1:
                merged[-1] = (prev_start, max(prev_end, end), prev_section)
                continue
        merged.append((start, end, section))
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
    pieces: list[tuple[int, int, str | None]] = []
    section: str | None = None

    for index, par in enumerate(paragraphs):
        if is_heading(par):
            section = (par.text or "").strip()
            continue

        bounds = _window(paragraphs, index)
        if bounds is None:
            continue

        start, end = bounds
        end = _list_tail(paragraphs, index)
        pieces.append((start, end, section))

    chunks: list[Chunk] = []
    for number, (start, end, section) in enumerate(_merge(pieces), start=1):
        chunks.append(
            Chunk(
                id=f"c{number}",
                section=section,
                text=_join(paragraphs[start : end + 1], section),
                first_par=start + 1,
                par_range=(start + 1, end + 1),
            )
        )
    return chunks


def extract(
    doc: DocumentRecord, path: Path, llm: Any = None
) -> ExtractResult:
    """Разобрать текстовую часть ТЗ и собрать контекстные куски.

    Позиции пока не извлекаются: для них нужен LLM, который подключается
    отдельным шагом. В ``stats`` попадает число собранных кусков.

    Args:
        doc: Запись описи документа.
        path: Путь к файлу ``.docx``.
        llm: Клиент LLM; в этой части разбора не используется.

    Returns:
        Результат разбора с пустым списком позиций и ``stats['candidates']``.
    """
    paragraphs = Document(str(path)).paragraphs
    chunks = build_chunks(paragraphs)

    return ExtractResult(
        positions=[],
        hard_cells=[],
        works=[],
        machines=[],
        warnings=[],
        dismantled=[],
        stats={"candidates": len(chunks)},
    )
