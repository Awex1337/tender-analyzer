"""Чистые функции сравнения позиций перечня оборудования и материалов.

Модуль не читает файлы и не обращается к LLM: все функции получают уже
разобранные данные и возвращают результат вычислений.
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
    "first_noun",
    "mass_kg",
    "marks",
    "numbers",
    "quantities_agree",
    "quantity_variants",
    "same_item",
    "similarity",
    "sum_key",
]

# Наименование + марка: марка нужна только когда её нет внутри наименования.
_NAME_MARK_RE = re.compile(r"(?<=\d)\s*[*xх×]\s*(?=\d)")
_NG_A_RE = re.compile(r"нг\s*\([аa]\)")
_STANDARD_RE = re.compile(r"(?<![а-я])(?:гост|ост|ту|сто)\s*р?\s*\d[\d.\-]*")

# Напряжение в разделе «кабель» вынимается из номера: «4х2,5-660» -> «4х2,5».
_VOLTAGE_RE = re.compile(
    r"([хx]\d+(?:[.,]\d+)?)(?:мк)?(?:\(n\))?-(?:0,66|1|450|660|1000)(?![\d.,])"
)
# Единицы площади и объёма: «мм2», «м3» не являются размерами.
_UNIT_DIGIT_RE = re.compile(r"(?<=м)[23](?!\d)")
# Размер: «50х4», «4х2,5х1000».
_SIZE_RE = re.compile(r"\d+(?:[.,]\d+)?(?:х\d+(?:[.,]\d+)?)+")
_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)?")

# Разделители заменяются пробелом, если между цифрами их нет.
_PUNCT_RE = re.compile(r"(?<!\d)[.,;:]|[.,;:](?!\d)")
_SPACES_RE = re.compile(r"\s+")

# Граница между цифрами и буквами: «4500мм» -> «4500 мм».
_DIGIT_LETTER_BOUNDARY_RE = re.compile(r"(?<=\d)(?=[^\W\d_])|(?<=[^\W\d_])(?=\d)")


# Перечисления стандартов и марок, которые не помогают отличить позицию.
_STOP_MARKS = frozenset({"гост", "ост", "ту", "сто", "ухл", "хл"})

# Латинские похожие буквы внутри смешанных с кириллицей слов.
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

_CYRILIC_LETTER_RE = re.compile(r"[а-яё]")
_LATIN_LETTER_RE = re.compile(r"[a-z]")
_UPPER_RE = re.compile(r"[A-ZА-ЯЁ]")
_WORD_LETTERS_RE = re.compile(r"[^\W\d_]+", re.UNICODE)

# Перевод базовой единицы в каноническую: множитель и целевая единица.
_UNIT_FACTORS: dict[str, tuple[float, str]] = {
    "т": (1000.0, "кг"),
    "км": (1000.0, "м"),
    "компл": (1.0, "шт"),
}

# Единицы, для которых масса килограммов даёт количество в штуках.
_PIECE_UNITS = frozenset({"шт", "м"})

# Максимальная длина характеристики, которая попадает в сравнение.
_MAX_PARAMS_LEN = 40

# Пороги совпадения: (token_set_ratio, token_sort_ratio).
_SAME_ITEM_THRESHOLDS = (88.0, 60.0)
_NESTED_THRESHOLDS = (85.0, 55.0)

# Допуск расхождения количества: 1 %.
_QTY_TOLERANCE = 0.01


def _clean(text: str) -> str:
    """Починить кракозябру, нормализовать текст и вычленить только цифры.

    Применяются общие правила: знак умножения между цифрами становится ``х``,
    ``нг(А)`` сворачивается в ``нг``, ссылки на стандарты удаляются.

    Args:
        text: Исходный текст позиции или характеристики.

    Returns:
        Нормализованная строка без стандартов.
    """
    result = norm_text(fix_mojibake(text))
    result = _NAME_MARK_RE.sub("х", result)
    result = _NG_A_RE.sub("нг", result)
    result = _STANDARD_RE.sub("", result)
    # Знаки препинания (дефис, слэш, запятая) сохраняются: они входят в марки.
    return _SPACES_RE.sub(" ", result).strip()


def compare_text(p: Position, params: bool = True) -> str:
    """Собрать сравнимый текст позиции: наименование, марка и параметры.

    Марка добавляется, только если её нормализованный текст не встречается внутри
    нормализованного наименования. Характеристики добавляются, когда в тексте ещё
    нет цифр, характеристика короткая и в ней нет указания на массу.

    Args:
        p: Позиция перечня.
        params: Добавлять ли характеристику.

    Returns:
        Строка, пригодная для поиска размеров и чисел.
    """
    parts = [_clean(p.name)]
    if p.mark:
        mark = _clean(p.mark)
        if mark and mark not in parts[0]:
            parts.append(mark)
    text = " ".join(parts)

    if params and p.characteristics and not _NUMBER_RE.search(text):
        chars = _clean(p.characteristics)
        if len(chars) <= _MAX_PARAMS_LEN and "масс" not in p.characteristics.lower():
            parts.append(chars)
            text = " ".join(parts)
    return text


def sum_key(p: Position) -> str:
    """Ключ суммирования позиции: сравнимый текст без знаков препинания.

    Args:
        p: Позиция перечня.

    Returns:
        Строка со словами через одиночный пробел.
    """
    text = compare_text(p, params=False)
    text = re.sub(r"[()\[\]{}\"'«»“”]", " ", text)
    text = _PUNCT_RE.sub(" ", text)
    return _SPACES_RE.sub(" ", text).strip()


def numbers(text: str) -> tuple[set[str], Counter[str]]:
    """Разложить текст на размеры и прочие числа.

    Сначала из текста убирается напряжение, стоящее после размера, затем цифры
    единиц «мм2» и «м3». Из оставшегося текста вынимаются размеры, а из текста без
    размеров — остальные числа с сохранением повторений.

    Args:
        text: Результат :func:`compare_text`.

    Returns:
        Пара «множество размеров» и «счётчик прочих чисел».
    """
    text = _VOLTAGE_RE.sub(r"\1 ", text)
    text = _UNIT_DIGIT_RE.sub(" ", text)

    sizes = {match.group().replace(".", ",") for match in _SIZE_RE.finditer(text)}
    rest = _SIZE_RE.sub(" ", text)
    counts = Counter(
        match.group().replace(".", ",") for match in _NUMBER_RE.finditer(rest)
    )
    return sizes, counts


def similarity(a: str, b: str) -> tuple[float, float]:
    """Оценить близость двух строк по укороченным словам.

    Слова из букв длиной не меньше трёх символов усекаются до четырёх символов,
    чтобы «вакуумный» и «вакуумные» давали один токен.

    Args:
        a: Первая строка.
        b: Вторая строка.

    Returns:
        Пара ``(token_set_ratio, token_sort_ratio)``.
    """

    def shorten(text: str) -> str:
        def repl(match: re.Match[str]) -> str:
            word = match.group()
            letters = _CYRILIC_LETTER_RE.findall(word) + _LATIN_LETTER_RE.findall(word)
            # Усекаем буквенную часть слова, не задевая цифры внутри токена.
            return word[: len(word) - len(letters) + min(len(letters), 4)]

        # Стык цифры и буквы разбивается пробелом, чтобы «4500мм» и «4500 мм»
        # давали одинаковые токены.
        text = _DIGIT_LETTER_BOUNDARY_RE.sub(" ", text)
        return _WORD_LETTERS_RE.sub(repl, text)

    left, right = shorten(a.lower()), shorten(b.lower())
    return (
        float(fuzz.token_set_ratio(left, right)),
        float(fuzz.token_sort_ratio(left, right)),
    )


def mass_kg(p: Position) -> float | None:
    """Достать массу одной позиции в килограммах из характеристики.

    Args:
        p: Позиция перечня.

    Returns:
        Масса в килограммах или ``None``, если она не указана.
    """
    if not p.characteristics:
        return None
    match = re.search(
        r"(?i)масс[^:;]*кг[^:;]*:\s*(\d+(?:[ \u00a0]\d{3})*(?:[.,]\d+)?)",
        p.characteristics,
    )
    if match is None:
        return None
    raw = match.group(1).replace(" ", "").replace("\u00a0", "").replace(",", ".")
    try:
        return float(raw)
    except ValueError:
        return None


def quantity_variants(p: Position) -> list[tuple[float, str | None]]:
    """Перечислить варианты количества позиции в согласуемых единицах.

    Базовая единица переводится в каноническую (т -> кг, км -> м, компл -> шт).
    Когда известна масса килограммов, а единица не задана либо равна «шт» или «м»,
    добавляется вариант «количество × масса».

    Args:
        p: Позиция перечня.

    Returns:
        Список пар «количество, единица»; пустой, если количество неизвестно.
    """
    if p.quantity is None:
        return []

    unit = p.unit.strip().lower() if p.unit else None
    factor, canonical = _UNIT_FACTORS.get(unit or "", (1.0, unit))
    # Без базовой единицы канонической единицы тоже нет: «компл» -> «шт» не должно
    # мешать согласованию с позицией, где единица не указана.
    variants = [(p.quantity * factor, canonical if unit else None)]

    mass = mass_kg(p)
    if mass is not None and (unit is None or unit in _PIECE_UNITS):
        variants.append((p.quantity * mass, "кг"))
    return variants


def quantities_agree(a: Position, b: Position) -> bool:
    """Согласуются ли количества двух позиций в общей единице.

    Пары считаются согласующимися, если единицы совпадают либо одна из них не
    задана, а расхождение количества не превышает одного процента.

    Args:
        a: Первая позиция.
        b: Вторая позиция.

    Returns:
        ``True``, когда нашлась подходящая пара вариантов.
    """
    for qty_a, unit_a in quantity_variants(a):
        for qty_b, unit_b in quantity_variants(b):
            if unit_a != unit_b and unit_a is not None and unit_b is not None:
                continue
            if abs(qty_a - qty_b) <= _QTY_TOLERANCE * max(qty_a, qty_b):
                return True
    return False


def marks(p: Position) -> set[str]:
    """Собрать значимые слова-марки из наименования и марки позиции.

    Обозначения «(А)» и «(A)» отбрасываются, слова приводятся к нижнему регистру,
    латинские похожие буквы — к кириллическим. Слова стандартов и аббревиатуры
    volt-линий исключаются.

    Args:
        p: Позиция перечня.

    Returns:
        Множество марок; пустое, если значимых слов нет.
    """
    result: set[str] = set()
    for raw in (p.name, p.mark):
        if not raw:
            continue
        text = re.sub(r"\([АA]\)", " ", raw)
        for word in _WORD_LETTERS_RE.findall(text):
            if len(_UPPER_RE.findall(word)) < 2:
                continue
            lowered = word.lower().translate(_HOMOGLYPHS)
            if lowered in _STOP_MARKS:
                continue
            result.add(lowered)
    return result


def first_noun(p: Position) -> str:
    """Первое существительное наименования, укороченное до четырёх букв.

    Args:
        p: Позиция перечня.

    Returns:
        Укороченное слово или пустая строка.
    """
    for word in _WORD_LETTERS_RE.findall(p.name):
        if _CYRILIC_LETTER_RE.search(word):
            return word[:4].lower()
    return ""


def same_item(a: Position, b: Position) -> str | None:
    """Определить, по какому признаку две позиции описывают один предмет.

    Позиции с несовпадающими размерами отбрасываются сразу. Затем проверяются
    равенство и вложенность наборов чисел: равенство даёт «марка» либо «числа»,
    вложенность — «количество».

    Args:
        a: Первая позиция.
        b: Вторая позиция.

    Returns:
        Причина совпадения («марка», «числа», «количество») или ``None``.
    """
    sizes_a, counts_a = numbers(compare_text(a))
    sizes_b, counts_b = numbers(compare_text(b))

    if sizes_a and sizes_b and sizes_a != sizes_b:
        return None
    if bool(sizes_a) != bool(sizes_b) and not quantities_agree(a, b):
        return None

    equal = (
        sizes_a == sizes_b
        and counts_a == counts_b
        and (bool(sizes_a) or bool(sizes_b) or bool(counts_a) or bool(counts_b))
    )
    nested = counts_a <= counts_b or counts_b <= counts_a

    if equal:
        # Наименование без марки: марка добавляется только когда её нет внутри
        # наименования, поэтому в сравнении первых слов она лишняя.
        head_a, head_b = compare_text(a, params=False), compare_text(b, params=False)
        if first_noun(a) and first_noun(a) == first_noun(b) and marks(a) & marks(b):
            return "марка"
        set_ratio, sort_ratio = similarity(head_a, head_b)
        if set_ratio >= _SAME_ITEM_THRESHOLDS[0] and sort_ratio >= _SAME_ITEM_THRESHOLDS[1]:
            return "числа"
        # Общая марка при отсутствии конфликтующих размеров опознаёт предмет.
        if marks(a) & marks(b) and not (sizes_a and sizes_b):
            return "марка"
        # Марок нет ни у одной позиции: равные числа и согласованное количество
        # означают тот же предмет, даже если одно наименование длиннее другого.
        if (
            not marks(a)
            and not marks(b)
            and counts_a == counts_b
            and quantities_agree(a, b)
        ):
            return "числа"

    if nested and quantities_agree(a, b):
        set_ratio, sort_ratio = similarity(compare_text(a), compare_text(b))
        if set_ratio >= _NESTED_THRESHOLDS[0] and sort_ratio >= _NESTED_THRESHOLDS[1]:
            return "количество"

    return None
