"""Чистые функции сравнения позиций перечня.

Модуль не читает файлы и не обращается к LLM: все функции получают уже
разобранные :class:`~tender.schema.Position` и возвращают строки, числа или
причину совпадения.
"""

from __future__ import annotations

import re
from collections import Counter

from rapidfuzz import fuzz

from tender.normalize import norm_text
from tender.pdf.layout import fix_mojibake
from tender.schema import Position

__all__ = [
    "compare_text",
    "sum_key",
    "numbers",
    "similarity",
    "mass_kg",
    "quantity_variants",
    "quantities_agree",
    "marks",
    "first_noun",
    "same_item",
]

# «4х2,5» / «4 x 2.5» -> «4х2,5»: знак умножения между цифрами.
_MULTIPLY_RE = re.compile(r"(?<=\d)\s*[*xх×]\s*(?=\d)")

# «нг(А)» / «нг(a)» -> «нг».
_NG_RE = re.compile(r"нг\s*\([аa]\)")

# Стандарты: «ГОСТ 103-2006», «ОСТ 4ХС...», «ТУ р 1234».
_STANDARD_RE = re.compile(r"(?<![а-я])(?:гост|ост|ту|сто)\s*р?\s*\d[\d.\-]*")

# Напряжение после «-»: «-660», «-0,66 кВ», «-1000(1)».
_VOLTAGE_RE = re.compile(
    r"([хx]\d+(?:[.,]\d+)?)(?:мк)?(?:\(n\))?-(?:0,66|1|450|660|1000)(?![\d.,])"
)

# Разрядность площади/объёма: «мм2», «м3».
_UNIT_DIGIT_RE = re.compile(r"(?<=м)[23](?!\d)")

# Размер: «50х4», «4х2,5х100» (знак умножения может быть латинским).
_SIZE_RE = re.compile(r"\d+(?:[.,]\d+)?(?:[хx]\d+(?:[.,]\d+)?)+")

# Единица, приклеенная к числу: «4500мм» -> «4500 мм».
_UNIT_SUFFIX_RE = re.compile(r"(?<=\d)(мм|мм2|мм3|см|м2|м3|м|кг|г|т|шт|мк)")

# Одиночное число.
_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)?")

# Разделители в sum_key: точка/запятая вне чисел становится пробелом.
_SEPARATOR_RE = re.compile(r"(?<!\d)[.,;:](?!\d)")

# Brackets and quotes turned into spaces in sum_key.
_BRACKETS_RE = re.compile(r"[()\[\]{}«»\"'„“”]")

# Масса в килограммах из характеристики.
_MASS_RE = re.compile(
    r"(?i)масс[^:;]*кг[^:;]*:\s*(\d+(?:[ \u00a0]\d{3})*(?:[.,]\d+)?)",
)

# Латинские двойники кириллицы внутри марок.
_HOMOGLYPHS = str.maketrans(
    {
        "a": "а",
        "b": "в",
        "c": "с",
        "e": "е",
        "h": "н",
        "k": "к",
        "m": "м",
        "o": "о",
        "p": "р",
        "t": "т",
        "x": "х",
        "y": "у",
    }
)

# Слова, которые не считаются маркой.
_STOP_MARKS = frozenset({"гост", "ост", "ту", "сто", "ухл", "хл"})

# Единицы, переводимые в базовую единицу.
_UNIT_TO_BASE: dict[str, tuple[str, float]] = {
    "т": ("кг", 1000.0),
    "км": ("м", 1000.0),
    "компл": ("шт", 1.0),
}

# Максимальная длина характеристики, которую добавляют к тексту.
_MAX_CHARS_LEN = 40

# Пороги совпадения: (token_set_ratio, token_sort_ratio).
_NUMBERS_MIN = (88.0, 60.0)
_QUANTITY_MIN = (85.0, 55.0)

# Допуск расхождения количества.
_QTY_TOLERANCE = 0.01


def _clean(text: str) -> str:
    """Починить кракозябру, нормализовать текст и убрать стандарты с «нг(А)»."""
    result = norm_text(fix_mojibake(text))
    result = _NG_RE.sub("нг", result)
    return _STANDARD_RE.sub("", result)


def compare_text(p: Position, params: bool = True) -> str:
    """Собрать сравнимый текст позиции: имя, марка и (опционально) характеристики.

    Args:
        p: Позиция перечня.
        params: Добавлять ли характеристики, когда в тексте нет цифр.

    Returns:
        Строка с сохранёнными запятыми, скобками и суффиксами вроде «-1».
    """
    parts = [_clean(p.name)]
    if p.mark and norm_text(p.mark) not in norm_text(p.name):
        parts.append(_clean(p.mark))
    text = " ".join(part for part in parts if part)
    if params and not _NUMBER_RE.search(text) and p.characteristics:
        chars = p.characteristics.strip()
        if len(chars) <= _MAX_CHARS_LEN and "масс" not in chars.lower():
            extra = _clean(chars)
            if extra:
                text = f"{text} {extra}"
    return text


def sum_key(p: Position) -> str:
    """Ключ суммирования: сравнимый текст без скобок, кавычек и разделителей."""
    text = compare_text(p, params=False)
    text = _BRACKETS_RE.sub(" ", text)
    text = _SEPARATOR_RE.sub(" ", text)
    return " ".join(text.split())


def _normalize_size(size: str) -> str:
    """Привести размер к единому виду: ``х`` -> ``x``, точка -> запятая."""
    return size.replace("х", "x").replace(".", ",")


def numbers(text: str) -> tuple[set[str], Counter[str]]:
    """Вынуть из сравнимого текста размеры и остальные числа.

    Напряжение после размера отбрасывается, разрядность «мм2»/«м3» — тоже.

    Args:
        text: Результат :func:`compare_text`.

    Returns:
        Множество размеров и счётчик одиночных чисел.
    """
    stripped = _UNIT_DIGIT_RE.sub(" ", text)
    stripped = _UNIT_SUFFIX_RE.sub(r" \1", stripped)
    stripped = _VOLTAGE_RE.sub(r"\1 ", stripped)

    sizes = {_normalize_size(match.group()) for match in _SIZE_RE.finditer(stripped)}
    rest = _SIZE_RE.sub(" ", stripped)
    counts = Counter(
        match.group().replace(".", ",") for match in _NUMBER_RE.finditer(rest)
    )
    return sizes, counts


def stems(text: str) -> str:
    """Оставить только слова из букв и обрезать каждое до четырёх символов."""
    return " ".join(
        word[:4] for word in re.findall(r"[а-яa-z]+", text.lower()) if len(word) >= 3
    )


def similarity(a: str, b: str) -> tuple[float, float]:
    """Пары rapidfuzz-оценок: ``token_set_ratio`` и ``token_sort_ratio``."""
    return (
        float(fuzz.token_set_ratio(stems(a), stems(b))),
        float(fuzz.token_sort_ratio(stems(a), stems(b))),
    )


def mass_kg(p: Position) -> float | None:
    """Масса единицы в килограммах из характеристики или ``None``."""
    if not p.characteristics:
        return None
    match = _MASS_RE.search(p.characteristics)
    if match is None:
        return None
    return float(match.group(1).replace(" ", "").replace("\u00a0", "").replace(",", "."))


def quantity_variants(p: Position) -> list[tuple[float, str | None]]:
    """Возможные количества позиции в базовых единицах.

    Тонны переводятся в килограммы, километры в метры, комплект — в штуки. Если
    известна масса единицы, добавляется вариант «количество × масса».
    """
    if p.quantity is None:
        return []

    unit = p.unit
    base, factor = _UNIT_TO_BASE.get(unit, (unit, 1.0)) if unit else (None, 1.0)
    variants = [(p.quantity * factor, base)]

    mass = mass_kg(p)
    if mass is not None and unit in (None, "шт", "м"):
        variants.append((p.quantity * mass, "кг"))
    return variants


def _relative_diff(qty_a: float, qty_b: float) -> float:
    """Относительная разница двух количеств (0 при нулевых значениях)."""
    largest = max(abs(qty_a), abs(qty_b))
    if largest <= 0.0:
        return 0.0
    return abs(qty_a - qty_b) / largest


def quantities_agree(a: Position, b: Position) -> bool:
    """True, когда находится пара вариантов с совпадающей единицей и разницей <= 1%.

    Варианты «метры» и «килограммы» считаются совместимыми, если у одной из
    позиций известна масса единицы: длина переводится в массу через неё.
    """
    variants_a = quantity_variants(a)
    variants_b = quantity_variants(b)
    for qty_a, unit_a in variants_a:
        for qty_b, unit_b in variants_b:
            if unit_a != unit_b and unit_a is not None and unit_b is not None:
                if not _mass_compatible(unit_a, unit_b, variants_a, variants_b):
                    continue
            if _relative_diff(qty_a, qty_b) <= _QTY_TOLERANCE:
                return True
    return False


def _mass_compatible(
    unit_a: str | None,
    unit_b: str | None,
    variants_a: list[tuple[float, str | None]],
    variants_b: list[tuple[float, str | None]],
) -> bool:
    """True, когда одну из единиц можно перевести в другую через известную массу."""
    if "кг" not in {unit_a, unit_b}:
        return False
    return any(unit == "кг" for _, unit in variants_a) and any(
        unit == "кг" for _, unit in variants_b
    )


def marks(p: Position) -> set[str]:
    """Марки из имени и марки: слова с минимум двумя заглавными буквами."""
    found: set[str] = set()
    for raw in (p.name, p.mark):
        if not raw:
            continue
        text = raw.replace("(А)", " ").replace("(A)", " ")
        for word in re.findall(r"[^\W\d_]+", text):
            if sum(char.isupper() for char in word) < 2:
                continue
            normalized = word.lower().translate(_HOMOGLYPHS)
            if normalized not in _STOP_MARKS:
                found.add(normalized)
    return found


def first_noun(p: Position) -> str:
    """Первое слово имени с минимум четырьмя кириллическими буквами, обрезанное до четырёх."""
    for word in re.findall(r"[а-яё]+", p.name.lower()):
        if len(word) >= 4:
            return word[:4]
    return ""


def _sizes_differ(sizes_a: set[str], sizes_b: set[str]) -> bool:
    """True, когда размеры есть с обеих сторон и они не совпадают."""
    return bool(sizes_a) and bool(sizes_b) and sizes_a != sizes_b


def _nested(counts: Counter[str], other: Counter[str]) -> bool:
    """True, когда ``counts`` не превышает ``other`` ни по одному числу.

    Пустой счётчик вложенным не считается: иначе любое число из другой позиции
    выглядело бы «покрытым» и правило количества срабатывало бы ложно.
    """
    if not counts or not other:
        return False
    return all(counts[number] <= amount for number, amount in other.items())


def _covers(counts: Counter[str], other: Counter[str]) -> bool:
    """True, когда каждое число ``counts`` встречается в ``other`` с тем же кратным.

    В отличие от :func:`_nested` пустой счётчик допускается: позиция без чисел
    (например, «Выключатель вакуумный») ничего не противоречит другой стороне.
    """
    return all(counts[number] <= amount for number, amount in other.items())


def same_item(a: Position, b: Position) -> str | None:
    """Причина считать позиции одним и тем же предметом или ``None``.

    Возможные причины: ``марка``, ``числа``, ``количество``.
    """
    text_a = compare_text(a)
    text_b = compare_text(b)
    sizes_a, counts_a = numbers(text_a)
    sizes_b, counts_b = numbers(text_b)

    if _sizes_differ(sizes_a, sizes_b):
        return None
    if bool(sizes_a) != bool(sizes_b) and not quantities_agree(a, b):
        return None

    equal = counts_a == counts_b and (bool(counts_a) or bool(counts_b))
    nested = _nested(counts_a, counts_b) or _nested(counts_b, counts_a)
    covers = _covers(counts_a, counts_b) and _covers(counts_b, counts_a)
    set_ratio, sort_ratio = similarity(text_a, text_b)

    if equal:
        if marks(a) & marks(b):
            return "марка"
        noun = first_noun(a)
        if noun and noun == first_noun(b):
            return "марка"

    if equal and set_ratio >= _NUMBERS_MIN[0] and sort_ratio >= _NUMBERS_MIN[1]:
        return "числа"

    # Размер указан только с одной стороны: решение принимает количество.
    if bool(sizes_a) != bool(sizes_b) and quantities_agree(a, b):
        if set_ratio >= _QUANTITY_MIN[0] and sort_ratio >= _QUANTITY_MIN[1]:
            return "количество"

    if (nested or covers) and quantities_agree(a, b):
        if set_ratio >= _QUANTITY_MIN[0] and sort_ratio >= _QUANTITY_MIN[1]:
            return "количество"

    return None
