"""Разбор свободной строки перечня («формулы») на позиции с количеством и единицей.

Модуль работает только на регулярных выражениях: никаких обращений к LLM и к сети.
Основная сложность — отделить единицу измерения от наименования, когда в самом
наименовании есть цифры и буквы, похожие на единицы («WDU 2,5», «3х4-660»).
"""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

from tender.normalize import norm_unit

__all__ = ["FormulaItem", "FormulaResult", "fix_unit", "parse_formula"]

# Единицы измерения, которые встречаются в свободных строках перечня.
U = r"(?:шт|п\.?\s*м|м\.?\s*п|м3|м2|м³|м²|м|кг|т\.?\s*н|тн|т|компл|км|л)"

# Границы позиций: единица измерения, за которой идёт запятая/точка с запятой
# (или точка, за которой начинается строка с заглавной буквы либо кавычки).
# Флаг IGNORECASE здесь принципиально отсутствует: правило разбиения завязано
# на заглавную букву, по которой начинается следующая позиция.
SPLIT_RE = re.compile(
    r"(?<=\d)(\s*" + U + r"\.?)\s*(?:[,;]|\.(?=\s+[А-ЯЁA-Z«\x22]))\s*(?=\S)"
)

# Количество с единицей измерения в конце элемента: «- 6560 м.п.», «V = 158.16 м3».
QTY_RE = re.compile(
    r"(?:\s[-–—]\s*|\sV\s*=\s*|\s)(\d[\d\s]*(?:[.,]\d+)?)\s*(" + U + r")\.?\s*$"
)

# Строка, состоящая только из цифр и пробелов (например, «1 2 3 4 5 6»).
_ONLY_DIGITS_RE = re.compile(r"[\d\s]+")

# Ссылка вида «согласно 0070.0-ПВМ-ИОС1.2-Т4-ОЛ1».
_ACCORDING_RE = re.compile(r"согласно\s+(\S+)")

# Оговорка «в т.ч.»: вырезается только сама оговорка, следующее слово сохраняется.
_INCL_RE = re.compile(r"\bв\s*т\.?\s*ч\.?")

# Пробелы во всех формах.
_SPACES_RE = re.compile(r"\s+")

# Максимальная длина префикса перед двоеточием, который считается общим для строк.
_MAX_PREFIX_LEN = 150

# Символы, обрезаемые по краям наименования.
_TRIM_CHARS = " ,;:-–—"

# Символы, удаляемые по краям элемента перед разбором: любые пробелы (включая
# табы, переводы строк и неразрывный пробел из ячеек Excel) и разделители «,;».
_ELEMENT_TRIM = " \t\r\n\xa0\f\v,;"

# Символы, удаляемые с конца кода документа в «согласно <код>».
_CODE_TRIM = ".,;"

# Приведение написания единицы измерения к ключу справочника.
_UNIT_KEYS: dict[str, str] = {
    "мп": "м",
    "пм": "м",
    "тн": "т",
    "м³": "м3",
    "м²": "м2",
}


class FormulaItem(BaseModel):
    """Одна позиция, вычитанная из свободной строки перечня."""

    name: str
    quantity: float | None = None
    unit: str | None = None
    note: str | None = None
    raw: str


class FormulaResult(BaseModel):
    """Результат разбора строки: найденные позиции и неразобранные куски."""

    items: list[FormulaItem] = Field(default_factory=list)
    leftovers: list[str] = Field(default_factory=list)


def fix_unit(raw: str | None) -> str | None:
    """Привести сырое написание единицы измерения к канонической форме.

    Пустое значение даёт ``None``; из написания убираются точки и пробелы, после
    чего применяются частные замены («мп»/«пм» -> «м», «тн» -> «т», «м³» -> «м3»)
    и результат прогоняется через :func:`tender.normalize.norm_unit`.
    """
    if raw is None:
        return None

    key = re.sub(r"[.\s]", "", raw.lower())
    if not key:
        return None

    return norm_unit(_UNIT_KEYS.get(key, key))


def _split_body(body: str) -> list[str]:
    """Разбить строку на элементы: единица измерения остаётся в левой части."""
    elements: list[str] = []
    start = 0
    for match in SPLIT_RE.finditer(body):
        elements.append(body[start : match.end(1)])
        start = match.end()
    elements.append(body[start:])
    return elements


def _clean_name(name: str) -> tuple[str, str | None]:
    """Очистить наименование: вынуть «согласно <код>» и «в т.ч.», убрать мусор."""
    note: str | None = None

    match = _ACCORDING_RE.search(name)
    if match:
        note = match.group(1).strip(_CODE_TRIM) or None
        name = name[: match.start()] + name[match.end() :]

    name = _INCL_RE.sub(" ", name)
    name = _SPACES_RE.sub(" ", name).strip(_TRIM_CHARS)
    return name, note


def _parse_element(element: str) -> tuple[FormulaItem | None, str | None]:
    """Разобрать один элемент строки; ``(None, None)`` означает пустой элемент."""
    text = element.strip(_ELEMENT_TRIM)
    if not text or _ONLY_DIGITS_RE.fullmatch(text):
        return None, None

    match = QTY_RE.search(text)
    if match is None:
        return None, text

    quantity = float(re.sub(r"\s+", "", match.group(1)).replace(",", "."))
    name, note = _clean_name(text[: match.start()])
    if not name:
        return None, text

    return (
        FormulaItem(
            name=name,
            quantity=quantity,
            unit=fix_unit(match.group(2)),
            note=note,
            raw=text,
        ),
        None,
    )


def parse_formula(text: str) -> FormulaResult:
    """Разобрать свободную строку перечня на позиции с количеством и единицей.

    Строка сначала очищается от общего префикса перед двоеточием (например,
    «Выключатели автоматические:»), затем делится на элементы по единицам
    измерения. Элемент без количества уходит в ``leftovers``.

    Args:
        text: Свободная строка перечня (может быть пустой).

    Returns:
        :class:`FormulaResult` с найденными позициями и неразобранными кусками.
    """
    if not text or not text.strip():
        return FormulaResult()

    # Строка из одних цифр и пробелов позициями не является.
    if _ONLY_DIGITS_RE.fullmatch(text):
        return FormulaResult()

    # Общий префикс: текст до первого «:» без цифр и не длиннее 150 символов.
    prefix: str | None = None
    body = text
    head, separator, tail = text.partition(":")
    if separator and head.strip() and len(head.strip()) <= _MAX_PREFIX_LEN:
        if not any(char.isdigit() for char in head):
            prefix = head.strip()
            body = tail

    items: list[FormulaItem] = []
    leftovers: list[str] = []

    for element in _split_body(body):
        item, leftover = _parse_element(element)
        if item is not None:
            if prefix:
                item.name = f"{prefix} {item.name}"
            items.append(item)
        elif leftover is not None:
            leftovers.append(leftover)

    return FormulaResult(items=items, leftovers=leftovers)
