"""Разбор свободной строки перечня («формулы») на позиции с количеством и единицей.

Модуль работает только на регулярных выражениях: никаких обращений к LLM и к сети.
Основная сложность — отделить единицу измерения от наименования, когда в самом
наименовании есть цифры и буквы, похожие на единицы («WDU 2,5», «3х4-660»).
"""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

from tender.normalize import norm_unit

__all__ = ["FormulaItem", "FormulaResult", "fix_unit", "parse_formula", "U", "SPLIT_RE", "QTY_RE"]

# Единицы измерения, которые встречаются в свободных строках перечня.
U = r"(?:шт|п\.?\s*м|м\.?\s*п|м3|м2|м³|м²|м|кг|т\.?\s*н|тн|т|компл|км|л)"

# Границы позиций: единица измерения, за которой идёт запятая/точка с запятой
# (или точка, за которой начинается строка с заглавной буквы либо кавычки).
# Флаг IGNORECASE здесь принципиально отсутствует: правило разбиения завязано
# на заглавную букву, по которой начинается следующая позиция.
# Перед единицей должен стоять номер позиции: цифры, возможно отделённые
# пробелами («- 10 м», «6560 м.п.»). Без этого «кабель ВВГ - 10 м, провод ПуГВ»
# не делился бы вовсе, потому что перед «м» стоит пробел.
# Цифра количества вынесена в группу 1: lookbehind «(?<=\d)» не срабатывает,
# когда непосредственно перед единицей стоит пробел («- 10 м,»).
# Тире перед единицей («- 10 м,») — отдельная альтернатива: без неё граница не
# находится, когда перед единицей измерения нет цифры, а есть пробел.
SPLIT_RE = re.compile(
    r"(\d|[-–—])(\s*" + U + r"\.?)\s*(?:[,;]|\.(?=\s+[А-ЯЁA-Z«\x22]))\s*(?=\S)"
)

# Количество с единицей измерения в конце элемента: «- 6560 м.п.», «V = 158.16 м3».
QTY_RE = re.compile(
    r"(?:\s[-–—]\s*|\sV\s*=\s*|\s)(\d[\d \u00a0]*(?:[.,]\d+)?)\s*(" + U + r")\.?\s*$"
)

# Количество с единицей измерения в любом месте текста: нужно, чтобы проверить
# наличие тире у количества, не доходящего до конца элемента. Тире допускается и
# в начале текста («- 10 м»), иначе проверка тире для первого элемента не срабатывает.
_QTY_ANY_RE = re.compile(
    r"(?:^|(?<=\s))(?:[-–—]\s*|V\s*=\s*|\s*)(\d[\d \u00a0]*(?:[.,]\d+)?)\s*(" + U + r")\.?"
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

# Тире, отделяющее количество от наименования.
_DASHES = "-–—"

# Число букв в начале слова, по которым сравниваются generic-наименования.
_GENERIC_PREFIX_LEN = 4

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


def _split_body(body: str) -> list[tuple[str, int]]:
    """Разбить строку на элементы: ``(текст, конец)``; единица остаётся в тексте.

    Конец элемента нужен, чтобы проверить, заканчивается ли присоединённый кусок
    количеством с единицей измерения.
    """
    parts: list[tuple[str, int]] = []
    start = 0
    for match in SPLIT_RE.finditer(body):
        # Группа 1 — последняя цифра количества: она остаётся в левой части.
        parts.append((body[start : match.end(2)], match.end()))
        start = match.end()
    parts.append((body[start:], len(body)))
    return parts


def _starts_lowercase(text: str) -> bool:
    """True, когда первое буквенное слово элемента начинается со строчной буквы."""
    for char in text:
        if char.isalpha():
            return char.islower()
        if char.isdigit():
            return False
    return False


def _has_dash_quantity(text: str) -> bool:
    """True, когда **последнее** количество в ``text`` записано через тире («- 10 м»).

    Количество ищется в любом месте текста: у «кабель ВВГ - 10 м, провод ПуГВ»
    привязанное к концу ``QTY_RE`` нашло бы только последнее количество. Берётся
    именно последнее вхождение — оно и определяет, самодостаточен ли элемент.
    """
    matches = _QTY_ANY_RE.findall(text)
    if not matches:
        return False
    last = matches[-1]
    start = text.rfind(last[0])
    if start == -1:
        return False
    return text[max(0, start - 1) : start].strip() in ("", *_DASHES)


def _join_continuations(parts: list[tuple[str, int]]) -> list[tuple[str, int]]:
    """Присоединить куски, продолжающие предыдущую позицию строчной буквой.

    Кусок присоединяется через ``", "``, только если у предыдущего элемента
    количество записано без тире (характеристика вида «объем 0,17 м3») и
    присоединённый текст сам заканчивается количеством с единицей измерения.
    """
    joined: list[tuple[str, int]] = []
    for text, end in parts:
        if (
            joined
            and _starts_lowercase(text)
            and not _has_dash_quantity(joined[-1][0])
            and _QTY_ANY_RE.search(text) is not None
        ):
            previous, previous_end = joined[-1]
            joined[-1] = (f"{previous}, {text}", end)
        else:
            joined.append((text, end))
    return joined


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


def _generic_prefix(prefix: str, name: str) -> bool:
    """True, когда наименование элемента дублирует обобщающее слово префикса.

    Слова сравниваются по первым :data:`_GENERIC_PREFIX_LEN` буквам без учёта
    регистра: «Реле промежуточные: Реле указательное РУ21/1» не получает префикс.
    """
    prefix_word = next((word for word in prefix.split() if word.isalpha()), "")
    name_word = next((word for word in name.split() if word.isalpha()), "")
    if not prefix_word or not name_word:
        return False
    return (
        prefix_word[:_GENERIC_PREFIX_LEN].casefold()
        == name_word[:_GENERIC_PREFIX_LEN].casefold()
    )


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

    for element, _ in _join_continuations(_split_body(body)):
        item, leftover = _parse_element(element)
        if item is not None:
            if prefix and not _generic_prefix(prefix, item.name):
                item.name = f"{prefix} {item.name}"
            items.append(item)
        elif leftover is not None:
            leftovers.append(leftover)

    return FormulaResult(items=items, leftovers=leftovers)
