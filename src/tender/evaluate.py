"""Comparison of an extracted position list against the reference estimate."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache

from pydantic import BaseModel, Field
from rapidfuzz.fuzz import token_set_ratio, token_sort_ratio

from tender.normalize import _HOMOGLYPH_TABLE, norm_text, norm_unit, numeric_tokens
from tender.pdf.layout import fix_mojibake
from tender.schema import Position, PositionList, is_supply
from tender.word_match import NameParts, compare_names, split_name

__all__ = ["EvalReport", "QuantityMismatch", "evaluate", "report_markdown"]

# Absolute and relative tolerances used when two quantities are compared.
_QTY_ABS_TOL = 1e-6
_QTY_REL_TOL = 0.005

# Minimum Jaccard overlap of numeric tokens for a pair to stay admissible.
_NUMERIC_JACCARD_MIN = 0.5

# Result positions this similar (and equally quantified) count as duplicates.
_DUPLICATE_SCORE = 95.0

# Rows rendered per report section before the rest is folded into one line.
_MAX_SECTION_ROWS = 30

# Placeholder shown instead of a missing value in the report tables.
_BLANK = "—"

# Класс исполнения кабеля в скобках сразу после букв марки: «кввгэнг(а)-ls» -> «кввгэнг-ls».
_EXECUTION_CLASS_RE = re.compile(r"\((?:а|a)\)", re.IGNORECASE)

# Буква «о» (кириллическая \u043e или латинская o) рядом с цифрой или с «-цифрой» внутри токена с цифрами.
_LETTER_O_RE = re.compile(r"(?<=[0-9])[оo]|[оo](?=-?[0-9])", re.IGNORECASE)

# Буквенная последовательность: из неё выбираются марки.
_LETTER_RUN_RE = re.compile(r"[^\W\d_]+")

# Цифра, приклеенная к букве: «7б» распадается на «7» и «б».
_GLUED_DIGIT_RE = re.compile(r"(?<=\d)(?=[^\W\d_])|(?<=[^\W\d_])(?=\d)")

# Служебные слова, которые в марке ничего не значат.
_MARK_STOPWORDS = frozenset({"(а)", "гост", "ост", "ту", "сто", "ухл", "хл"})

# Знак умножения между цифрами приводится к кириллической «х».
_SIZE_MULTIPLY_RE = re.compile(r"(?<=\d)[x×*](?=\d)")

# Единицы площади и объёма: цифра сразу после «м» — часть обозначения, а не размер.
_UNIT_DIGIT_RE = re.compile(r"(?<=м)[23](?!\d)")

# Размер сечения: одна или несколько групп цифр, соединённых «х».
_SIZE_RE = re.compile(r"\d+(?:[.,]\d+)?(?:х\d+(?:[.,]\d+)?)*")

# Пробел вокруг дефиса убирается: «фр. 20-40» и «фр.20-40» — одно и то же.
_DASH_SPACES_RE = re.compile(r"\s*-\s*")

# Каждая позиция книги сравнивается с каждой строкой, а текст у них один и тот же:
# разобранный текст помнится, иначе длинный перечень сверяется минутами.
_remember = lru_cache(maxsize=1 << 15)

# Точка или запятая, оторванная пробелом от предыдущего токена, сливается с ним: «7 б .» -> «7 б.»
_DETACHED_PUNCT_RE = re.compile(r"\s+([.,])")

# Минимальная длина слова, чтобы участвовать в сравнении по основам.
_STEM_MIN_LEN = 3

# Длина основы слова при сравнении по основам.
_STEM_LEN = 4


# Вторая ступень сверки: количество, которое само по себе опознаёт строку, — дробное
# или не меньше этого. «2 шт» есть у половины перечня и ничего не доказывает.
_TELLING_QTY = 20

# Название эталона стоит в характеристиках: порог сходства, минимальная длина и оценка пары.
_DESCRIBED_RATIO = 90.0
_DESCRIBED_MIN_LEN = 15
_DESCRIBED_SCORE = 1000.0

# Слова работ и общие слова: они не говорят, о каком материале речь.
_WORK_STEMS = frozenset(
    "устро монта покры засып уклад окрас защит расхо слоя слоев посло толщи диаме серии марки "
    "соста компл анало цвета издел матер разме номин напря метал конст прокл устан".split()
)

# Код изделия или материала: «в20», «ко-198», «20-40», «5х35».
_CODE_RE = re.compile(r"(?:[а-я]+-?)?\d+(?:[.\-х]\d+)*")

# Исполнение кабеля: «нг(А)-LS» и «нг(А)-FRLS» — разные изделия.
_FIRE_CLASS_RE = re.compile(r"нг\s*(?:\([^)]{1,4}\))?[\s-]*(?:нг)?[\s-]*(fr)?[\s-]*(ls|[hн]f)")

# Второе количество той же поставки, записанное при разборе в примечание.
_OTHER_QTY_RE = re.compile(r"то же количество: ([\d.]+(?:e[+-]?\d+)?) (\S+)")


# Сколько слов длинного названия должно найтись в коротком, когда слов поровну не вышло.
_WORDS_COVERAGE_MIN = 0.5

# Количество, дописанное в конец названия: «название – 2 шт.», «название (2 шт)».
_QTY_TAIL_RE = re.compile(
    r"(?:\s*[–—-]\s+|[\s(]+[–—-]?)(\d+(?:[.,]\d+)?)\s*([^\W\d_][^\s()]*)\s*\)?[\s.;]*$"
)

# Перед числом стоит начало размера или дроби («2 х 5 м», «0 , 1 м»): это не количество.
_UNFINISHED_NUMBER_RE = re.compile(r"(?:\d\s*[xх×*]|\d\s+[.,])$", re.IGNORECASE)


class QuantityMismatch(BaseModel):
    """A matched pair whose quantities disagree."""

    gold: Position
    pred: Position
    score: float


class WordPair(BaseModel):
    """Пара, которая сошлась только с точностью до падежа или опечатки."""

    gold: Position
    pred: Position


class EvalReport(BaseModel):
    """Outcome of comparing a prediction against the reference estimate."""

    gold_count: int
    pred_count: int
    matched: int
    missed: list[Position] = Field(default_factory=list)
    extras: list[Position] = Field(default_factory=list)
    quantity_mismatches: list[QuantityMismatch] = Field(default_factory=list)
    pred_duplicates: int
    recall: float
    precision: float
    quantity_accuracy: float
    unit_accuracy: float
    category_accuracy: float
    unit_coverage: float
    category_coverage: float
    extra: int
    # Из них найдено по количеству и признаку материала, а не по названию.
    matched_by_quantity: int = 0
    # Пары, найденные с точностью до падежа и опечатки: их стоит просмотреть глазами.
    word_pairs: list[WordPair] = Field(default_factory=list)


def _position_text(position: Position) -> str:
    """Similarity text of a position: its name followed by an optional mark."""
    return norm_text(f"{position.name} {position.mark or ''}")


def _display_name(position: Position) -> str:
    """Readable label used in the report tables."""
    return f"{position.name} {position.mark or ''}".strip()


def _label(position: Position) -> str:
    """Наименование с маркой: по этой строке позиции и сравниваются."""
    return f"{position.name} {position.mark or ''}"


@_remember
def _match_text(label: str) -> str:
    """Текст сопоставления позиции: наименование с маркой, нормализованный и приведённый к общим эквивалентам.

    Снимают класс исполнения кабеля в скобках («кввгэнг(а)-ls» -> «кввгэнг-ls»), убирают
    пробелы вокруг дефиса и присоединяют оторванную точку или запятую к предыдущему токену,
    и внутри токенов с цифрами заменяют букву «о» на ноль («о-1» == «0-1»). Запятые в числах
    не трогаются, поэтому «4х2,5» и «4х25» остаются разными.
    """
    # Кракозябры чинятся до нормализации: norm_text переводит строку в нижний регистр и
    # меняет символы, после чего fix_mojibake уже не узнаёт «í» в диапазоне U+00C0..U+00FF.
    text = norm_text(fix_mojibake(label))
    text = _EXECUTION_CLASS_RE.sub("", text)
    # «фр. 20-40» и «фр.20-40», «7 б . поворот» и «7б. поворот» должны совпадать.
    text = _DASH_SPACES_RE.sub("-", _DETACHED_PUNCT_RE.sub(r"\1", text))
    return " ".join(
        _LETTER_O_RE.sub("0", token) if any(char.isdigit() for char in token) else token
        for token in text.split()
    )


@_remember
def _mark_words(label: str) -> frozenset[str]:
    """Значимые слова марки позиции: приведённые к нижнему регистру и кириллице.

    Берутся только буквенные последовательности с двумя и более заглавными буквами
    («БР-44» даёт «бр»); служебные слова («(а)», «гост», «ту» и тали) отбрасываются.
    """
    words: set[str] = set()
    # Марка — это буквы: цифры («20-40», «1.234-5») в ней не участвуют, поэтому
    # буквенные последовательности ищутся регулярным выражением по всему тексту.
    for token in _LETTER_RUN_RE.findall(label):
        # Маркой считается последовательность с двумя и более заглавными буквами.
        if sum(char.isupper() for char in token) < 2:
            continue
        word = token.lower().translate(_HOMOGLYPH_TABLE)
        if word in _MARK_STOPWORDS:
            continue
        words.add(word)
    return frozenset(words)


@_remember
def _size_tokens(label: str) -> frozenset[str]:
    """Размеры позиции: числа и сечения из наименования и марки.

    Знак умножения между цифрами становится «х», латинские двойники — кириллицей,
    цифры единиц измерения («мм2», «м3») вырезаются.
    """
    text = norm_text(fix_mojibake(label))
    # Латинские двойники приводятся к кириллице явно: знак «х» в сечении ищется кириллический.
    text = text.translate(_HOMOGLYPH_TABLE)
    text = _SIZE_MULTIPLY_RE.sub("х", text)
    text = _UNIT_DIGIT_RE.sub("", text)
    return frozenset(match.group().replace(".", ",") for match in _SIZE_RE.finditer(text))


@_remember
def _stems(label: str) -> frozenset[str]:
    """Основы слов позиции: только буквенные слова не короче трёх символов, обрезанные до четырёх.

    Слова ищутся регулярным выражением, а не ``split()``: токены вроде «фр.20-40» и «7б.»
    иначе дают основы из пунктуации и цифр вместо букв «фр» и «б».
    """
    text = norm_text(fix_mojibake(label))
    return frozenset(
        word[:_STEM_LEN]
        for word in re.findall(r"[^\W\d_]+", text)
        if len(word) >= _STEM_MIN_LEN
    )


def _pair_score(gold: Position, pred: Position, threshold: float) -> float | None:
    """Оценка пары позиций или ``None``, когда пара недопустима.

    Сначала работает обычное правило допустимости. Дальше пара отсеивается, когда
    марки не пересекаются или размеры с «х» противоречат друг другу. При ``s`` ниже
    порога пара всё равно допускается, когда наборы чисел совпадают, количества
    согласуются и основы слов совпадают: тогда возвращается сам порог.
    """
    gold_text = _match_text(_label(gold))
    pred_text = _match_text(_label(pred))
    score = token_set_ratio(gold_text, pred_text)
    if _admissible(score, threshold, gold_text, pred_text):
        return score

    gold_marks = _mark_words(_label(gold))
    pred_marks = _mark_words(_label(pred))
    if gold_marks and pred_marks and not gold_marks & pred_marks:
        return None

    gold_sizes = {token for token in _size_tokens(_label(gold)) if "х" in token}
    pred_sizes = {token for token in _size_tokens(_label(pred)) if "х" in token}
    if gold_sizes and pred_sizes and gold_sizes != pred_sizes:
        return None

    # Числа для правил допустимости ниже берутся из сечений и размеров, а не из всех токенов.
    gold_numbers = _size_tokens(_label(gold))
    pred_numbers = _size_tokens(_label(pred))
    if score >= threshold:
        if (
            not gold_numbers
            or not pred_numbers
            or gold_numbers <= pred_numbers
            or pred_numbers <= gold_numbers
            or _jaccard(gold_numbers, pred_numbers) >= _NUMERIC_JACCARD_MIN
        ):
            return score

    if (
        gold_numbers
        and gold_numbers == pred_numbers
        and _quantities_agree(gold.quantity, pred.quantity)
        and token_set_ratio(" ".join(_stems(_label(gold))), " ".join(_stems(_label(pred)))) >= threshold
    ):
        return threshold

    return None


def _jaccard(left: set[str], right: set[str]) -> float:
    """Jaccard similarity of two token sets (``0.0`` for two empty sets)."""
    union = left | right
    if not union:
        return 0.0
    return len(left & right) / len(union)


def _quantities_agree(gold_qty: float | None, pred_qty: float | None) -> bool:
    """True when both quantities are known and fall inside the tolerance band."""
    if gold_qty is None or pred_qty is None:
        return False
    return abs(gold_qty - pred_qty) <= _QTY_ABS_TOL + _QTY_REL_TOL * abs(gold_qty)


def _quantities_equal(gold_qty: float | None, pred_qty: float | None) -> bool:
    """True when both quantities are missing or agree within the tolerance band."""
    if gold_qty is None and pred_qty is None:
        return True
    return _quantities_agree(gold_qty, pred_qty)


@_remember
def _numbers(text: str) -> frozenset[str]:
    """Числа из текста сопоставления."""
    return frozenset(numeric_tokens(text))


def _admissible(score: float, threshold: float, gold_text: str, pred_text: str) -> bool:
    """A pair is admissible when it is similar enough and its numbers do not clash."""
    if score < threshold:
        return False

    gold_numbers = _numbers(gold_text)
    pred_numbers = _numbers(pred_text)
    # The numeric constraint only applies when both sides actually carry numbers.
    if not gold_numbers or not pred_numbers:
        return True
    return _jaccard(gold_numbers, pred_numbers) >= _NUMERIC_JACCARD_MIN


def _match(
    gold_positions: list[Position], pred_positions: list[Position], threshold: float
) -> list[tuple[int, int, float]]:
    """Pair positions one-to-one greedily, best score first."""
    candidates: list[tuple[float, int, float, int, int, float]] = []
    for gold_idx, gold_position in enumerate(gold_positions):
        for pred_idx, pred_position in enumerate(pred_positions):
            score = _pair_score(gold_position, pred_position, threshold)
            if score is None:
                continue
            # При равных оценях выше стоит пара с согласующимися количествами.
            qty_rank = 0 if _quantities_agree(gold_position.quantity, pred_position.quantity) else 1
            tiebreak = token_sort_ratio(_match_text(_label(gold_position)), _match_text(_label(pred_position)))
            candidates.append((-score, qty_rank, -tiebreak, gold_idx, pred_idx, score))

    # Best scores first; ties are broken by quantities, name similarity and list order.
    candidates.sort()

    taken_gold: set[int] = set()
    taken_pred: set[int] = set()
    pairs: list[tuple[int, int, float]] = []
    for _, _, _, gold_idx, pred_idx, score in candidates:
        if gold_idx in taken_gold or pred_idx in taken_pred:
            continue
        taken_gold.add(gold_idx)
        taken_pred.add(pred_idx)
        pairs.append((gold_idx, pred_idx, score))
    return pairs


def _words_score(
    gold: Position, pred: Position, gold_parts: NameParts, pred_parts: NameParts
) -> float | None:
    """Оценка пары, где названия отличаются падежом или опечаткой, или ``None``.

    Марки, сечения и числа совпадают точно (:func:`compare_names`). Если слова в обоих
    названиях одни и те же и отличаются только окончаниями, этого достаточно. Опечатка
    или лишнее слово прощаются, когда совпали ещё количество и единица.
    """
    found = compare_names(gold_parts, pred_parts)
    if found is None:
        return None
    paired = found.same + found.typos
    # Одно общее слово без марки или размера ничего не доказывает.
    if paired < 2 and not gold_parts.codes:
        return None
    supply = _same_supply(gold, pred)
    if found.typos or found.unpaired:
        coverage = paired / (paired + found.unpaired)
        # Слов с опечаткой не больше, чем верных свидетелей: слов и кодов.
        witnesses = found.same + len(gold_parts.codes)
        if not supply or coverage < _WORDS_COVERAGE_MIN or found.typos > witnesses:
            return None
    return 100.0 * supply - 10.0 * found.typos - found.unpaired


def _name_without_quantity(position: Position) -> str:
    """Название с маркой без количества в конце, если оно повторяет количество самой строки.

    Другое число или другая единица остаются в названии: это может быть характеристика.
    """
    text = f"{position.name} {position.mark or ''}".rstrip()
    tail = _QTY_TAIL_RE.search(text)
    if tail is None or position.unit is None:
        return text
    rest = text[: tail.start()].rstrip()
    if not rest or _UNFINISHED_NUMBER_RE.search(rest):
        return text
    same_quantity = _quantities_agree(position.quantity, float(tail[1].replace(",", ".")))
    if not same_quantity or norm_unit(tail[2]) != norm_unit(position.unit):
        return text
    return rest


def _match_by_words(
    gold_positions: list[Position],
    pred_positions: list[Position],
    pairs: list[tuple[int, int, float]],
) -> list[tuple[int, int, float]]:
    """Пары, которые не сошлись по названию из-за падежа или опечатки."""
    gold_parts = [split_name(_name_without_quantity(p)) for p in gold_positions]
    pred_parts = [split_name(_name_without_quantity(p)) for p in pred_positions]
    return _match_rest(
        gold_positions,
        pred_positions,
        pairs,
        lambda gold_idx, pred_idx: _words_score(
            gold_positions[gold_idx],
            pred_positions[pred_idx],
            gold_parts[gold_idx],
            pred_parts[pred_idx],
        ),
    )


def _evidence_text(position: Position, extra: str = "") -> str:
    """Текст позиции для второй ступени: кириллица, единый знак размера и точка в числах."""
    return _evidence_form(f"{_label(position)} {extra}")


@_remember
def _evidence_form(line: str) -> str:
    """Строка в написании второй ступени."""
    text = norm_text(fix_mojibake(line))
    return re.sub(r"(?<=\d)[x×*](?=\d)", "х", text.translate(_HOMOGLYPH_TABLE)).replace(",", ".")


def _material_stems(text: str) -> set[str]:
    """Основы слов, которые называют материал, без слов работ."""
    return {word[:5] for word in re.findall(r"[^\W\d_]{4,}", text)} - _WORK_STEMS


def _codes(text: str) -> set[str]:
    """Коды из букв с цифрами и составные размеры; одиночные числа кодом не считаются."""
    return {code for code in _CODE_RE.findall(text) if not code.replace(".", "").isdigit()}


def _known_quantities(position: Position) -> list[tuple[float | None, str | None]]:
    """Количества позиции с единицами: основное и записанное в другой единице."""
    unit = norm_unit(position.unit) if position.unit else None
    others = [(float(qty), norm_unit(name)) for qty, name in _OTHER_QTY_RE.findall(position.note or "")]
    return [(position.quantity, unit), *others]


def _same_supply(gold: Position, pred: Position) -> bool:
    """True, когда количество позиции в единице эталона совпадает с эталоном."""
    unit = norm_unit(gold.unit) if gold.unit else None
    return any(
        _quantities_agree(gold.quantity, quantity) and (unit is None or other is None or unit == other)
        for quantity, other in _known_quantities(pred)
    )


def _is_described(gold: Position, pred: Position) -> bool:
    """True, когда название из эталона целиком стоит в характеристиках позиции."""
    text = _evidence_text(gold)
    if len(text) < _DESCRIBED_MIN_LEN or not pred.characteristics:
        return False
    described = norm_text(pred.characteristics).translate(_HOMOGLYPH_TABLE).replace(",", ".")
    return token_sort_ratio(text, described) >= _DESCRIBED_RATIO


def _evidence_score(gold: Position, pred: Position) -> float | None:
    """Оценка пары, где названия разные, а количество и материал одни, или ``None``.

    Сметчик пишет работу («Покрытие … мастикой»), документ — материал («Мастика …»).
    Пара допускается, когда совпали редкое количество, единица и хотя бы одно слово
    материала или код, а размеры, марки и исполнение кабеля друг другу не противоречат.
    """
    if _same_supply(gold, pred) and _is_described(gold, pred):
        return _DESCRIBED_SCORE
    quantity = gold.quantity
    if quantity is None or (float(quantity).is_integer() and quantity < _TELLING_QTY):
        return None
    if not _same_supply(gold, pred):
        return None
    gold_text, pred_text = _evidence_text(gold), _evidence_text(pred)
    gold_fire, pred_fire = (
        _FIRE_CLASS_RE.search(norm_text(f"{p.name} {p.mark or ''}")) for p in (gold, pred)
    )
    if gold_fire and pred_fire and gold_fire.groups() != pred_fire.groups():
        return None
    gold_marks, pred_marks = _mark_words(_label(gold)), _mark_words(_label(pred))
    if gold_marks and pred_marks and not gold_marks & pred_marks:
        return None
    pred_full = _evidence_text(pred, pred.characteristics or "")
    gold_codes, pred_codes = _codes(gold_text), _codes(pred_full)
    gold_sizes, pred_sizes = (
        {code for code in codes if re.fullmatch(r"[\d.]+(?:х[\d.]+)+", code)}
        for codes in (gold_codes, pred_codes)
    )
    if gold_sizes and pred_sizes and not gold_sizes & pred_sizes:
        return None
    shared = (_material_stems(gold_text) & _material_stems(pred_full)) | (gold_codes & pred_codes)
    return len(shared) * 10 + token_set_ratio(gold_text, pred_text) / 10 if shared else None


def _match_by_evidence(
    gold_positions: list[Position],
    pred_positions: list[Position],
    pairs: list[tuple[int, int, float]],
) -> list[tuple[int, int, float]]:
    """Пары среди позиций, которые не сошлись по названию: по количеству и материалу."""
    return _match_rest(
        gold_positions,
        pred_positions,
        pairs,
        lambda gold_idx, pred_idx: _evidence_score(
            gold_positions[gold_idx], pred_positions[pred_idx]
        ),
    )


def _match_rest(
    gold_positions: list[Position],
    pred_positions: list[Position],
    pairs: list[tuple[int, int, float]],
    score_of: Callable[[int, int], float | None],
) -> list[tuple[int, int, float]]:
    """Свести один к одному позиции, которых нет в ``pairs``, начиная с лучшей оценки."""
    taken_gold = {gold_idx for gold_idx, _, _ in pairs}
    taken_pred = {pred_idx for _, pred_idx, _ in pairs}
    candidates = sorted(
        (-score, gold_idx, pred_idx)
        for gold_idx in range(len(gold_positions))
        if gold_idx not in taken_gold
        for pred_idx in range(len(pred_positions))
        if pred_idx not in taken_pred and (score := score_of(gold_idx, pred_idx)) is not None
    )
    found: list[tuple[int, int, float]] = []
    for score, gold_idx, pred_idx in candidates:
        if gold_idx in taken_gold or pred_idx in taken_pred:
            continue
        taken_gold.add(gold_idx)
        taken_pred.add(pred_idx)
        found.append((gold_idx, pred_idx, -score))
    return found


def _count_duplicates(positions: list[Position]) -> int:
    """Count result positions that repeat another one of the same quantity."""
    texts = [_position_text(position) for position in positions]
    duplicates = 0

    for idx, position in enumerate(positions):
        for other_idx, other in enumerate(positions):
            if other_idx == idx:
                continue
            if not _quantities_equal(position.quantity, other.quantity):
                continue
            # token_sort_ratio, not token_set_ratio: the latter gives 100 whenever one name's
            # words are a subset of another's («Кабель» vs «Кабель ВВГ 3х2,5»).
            if token_sort_ratio(texts[idx], texts[other_idx]) >= _DUPLICATE_SCORE:
                duplicates += 1
                break

    return duplicates


def _ratio(numerator: int, denominator: int) -> float:
    """Share of ``numerator`` in ``denominator``, or ``0.0`` when it is empty."""
    if not denominator:
        return 0.0
    return numerator / denominator


@dataclass(frozen=True)
class EvaluatedPair:
    gold_index: int
    pred_index: int
    method: str
    score: float
    quantity: bool | None
    unit: bool | None
    category: bool | None
    evaluated_unit: str | None
    evaluated_category: str | None


@dataclass
class EvaluationTrace:
    """Исходные индексы до фильтрации. В обычный EvalReport не входит."""

    pred_indices: list[int] = field(default_factory=list)
    pairs: list[EvaluatedPair] = field(default_factory=list)


def evaluate(gold: PositionList, pred: PositionList, threshold: float = 80, *,
             trace: EvaluationTrace | None = None) -> EvalReport:
    """Compare the prediction ``pred`` against the reference estimate ``gold``.

    Сначала позиции сходятся по названию, затем оставшиеся — с точностью до падежа и
    опечатки (:func:`_words_score`), последними — по количеству и материалу
    (:func:`_evidence_score`).

    Работы и машины не сверяются: в листе «Мат» книги их нет.
    """
    if trace is not None:
        trace.pairs.clear()
        trace.pred_indices = [i for i, p in enumerate(pred.positions) if is_supply(p)]
    pred = pred.model_copy(update={"positions": [p for p in pred.positions if is_supply(p)]})
    pairs = _match(gold.positions, pred.positions, threshold)
    by_name_count = len(pairs)
    by_words = _match_by_words(gold.positions, pred.positions, pairs)
    pairs += by_words
    by_evidence = _match_by_evidence(gold.positions, pred.positions, pairs)
    pairs += by_evidence
    matched_gold = {gold_idx for gold_idx, _, _ in pairs}
    matched_pred = {pred_idx for _, pred_idx, _ in pairs}
    # Индексы остаются целыми: сортировка идёт по (-score, qty_rank, -tiebreak, gold_idx, pred_idx).

    missed = [p for idx, p in enumerate(gold.positions) if idx not in matched_gold]
    extras = [p for idx, p in enumerate(pred.positions) if idx not in matched_pred]

    quantity_ok = 0
    unit_comparable = 0
    unit_ok = 0
    unit_filled = 0
    category_comparable = 0
    category_ok = 0
    category_filled = 0
    mismatches: list[QuantityMismatch] = []

    for number, (gold_idx, pred_idx, score) in enumerate(pairs):
        gold_position = gold.positions[gold_idx]
        pred_position = pred.positions[pred_idx]
        if trace is not None:
            previous = quantity_ok, unit_ok, category_ok

        if _same_supply(gold_position, pred_position) or _quantities_agree(
            gold_position.quantity, pred_position.quantity
        ):
            quantity_ok += 1
        else:
            mismatches.append(
                QuantityMismatch(gold=gold_position, pred=pred_position, score=score)
            )

        # Единицы и категории считаются по парам, где поле заполнено в эталоне:
        # пустое поле в результате — это ошибка, а не отсутствие данных.
        if gold_position.unit is not None:
            unit_comparable += 1
            if pred_position.unit is not None:
                unit_filled += 1
                if norm_unit(gold_position.unit) == norm_unit(pred_position.unit):
                    unit_ok += 1
        if gold_position.category is not None:
            category_comparable += 1
            if pred_position.category is not None:
                category_filled += 1
                if gold_position.category == pred_position.category:
                    category_ok += 1

        if trace is not None:
            # Снимаем изменения штатных счётчиков, не повторяем критерии.
            method = ("name" if number < by_name_count else
                      "words" if number < by_name_count + len(by_words) else "evidence")
            quantity = quantity_ok > previous[0]
            if gold_position.quantity is None or (
                not quantity and pred_position.quantity is None and not _OTHER_QTY_RE.search(pred_position.note or "")
            ):
                quantity = None
            trace.pairs.append(EvaluatedPair(
                gold_idx, trace.pred_indices[pred_idx], method, score, quantity,
                None if gold_position.unit is None else unit_ok > previous[1],
                None if gold_position.category is None else category_ok > previous[2],
                pred_position.unit, pred_position.category,
            ))

    gold_count = len(gold.positions)
    pred_count = len(pred.positions)
    matched = len(pairs)

    return EvalReport(
        gold_count=gold_count,
        pred_count=pred_count,
        matched=matched,
        missed=missed,
        extras=extras,
        quantity_mismatches=mismatches,
        pred_duplicates=_count_duplicates(pred.positions),
        recall=_ratio(matched, gold_count),
        precision=_ratio(matched, pred_count),
        # Quantities are scored against the whole reference list.
        quantity_accuracy=_ratio(quantity_ok, gold_count),
        unit_accuracy=_ratio(unit_ok, unit_comparable),
        category_accuracy=_ratio(category_ok, category_comparable),
        unit_coverage=_ratio(unit_filled, unit_comparable),
        category_coverage=_ratio(category_filled, category_comparable),
        extra=pred_count - matched,
        matched_by_quantity=len(by_evidence),
        word_pairs=[
            WordPair(gold=gold.positions[gold_idx], pred=pred.positions[pred_idx])
            for gold_idx, pred_idx, _ in by_words
        ],
    )


def _format_quantity(value: float | None) -> str:
    """Render a quantity without the trailing ``.0`` of whole numbers."""
    if value is None:
        return _BLANK
    if float(value).is_integer():
        return str(int(value))
    return f"{value:.3f}".rstrip("0").rstrip(".")


def _format_percent(value: float) -> str:
    """Render a ratio as a percentage."""
    return f"{value * 100:.1f}%"


def _render_table(
    title: str,
    headers: tuple[str, ...],
    rows: list[list[str]],
    max_rows: int | None = _MAX_SECTION_ROWS,
) -> list[str]:
    """Render one Markdown section; long lists are truncated to ``max_rows`` rows.

    ``max_rows=None`` отключает усечение: в отчёт попадают все строки.
    """
    lines = [f"## {title}", ""]
    if not rows:
        return [*lines, "нет", ""]

    shown = rows if max_rows is None else rows[:max_rows]
    hidden = len(rows) - len(shown)

    lines.append("| " + " | ".join(headers) + " |")
    lines.append("|" + "|".join([" --- "] * len(headers)) + "|")
    for row in shown:
        lines.append("| " + " | ".join(row) + " |")
    if hidden > 0:
        lines.append(f"...и ещё {hidden}")
    lines.append("")
    return lines


def report_markdown(report: EvalReport, max_rows: int | None = 30) -> str:
    """Render ``report`` as a Russian Markdown document."""
    lines: list[str] = ["# Отчёт сверки с эталоном", ""]
    lines += _render_table(
        "Метрики",
        ("Метрика", "Значение"),
        [
            ["Полнота (recall)", _format_percent(report.recall)],
            ["Точность (precision)", _format_percent(report.precision)],
            ["Совпадение количеств", _format_percent(report.quantity_accuracy)],
            ["Совпадение единиц", _format_percent(report.unit_accuracy)],
            ["Совпадение категорий", _format_percent(report.category_accuracy)],
            ["Заполнено единиц", _format_percent(report.unit_coverage)],
            ["Заполнено категорий", _format_percent(report.category_coverage)],
        ],
    )
    lines += _render_table(
        "Показатели",
        ("Показатель", "Значение"),
        [
            ["Позиций в эталоне", str(report.gold_count)],
            ["Позиций в результате", str(report.pred_count)],
            ["Сопоставлено", str(report.matched)],
            ["— из них с точностью до падежа и опечатки", str(len(report.word_pairs))],
            ["— из них по количеству и материалу", str(report.matched_by_quantity)],
            ["Лишние строки", str(len(report.extras))],
            ["Дубликаты в результате", str(report.pred_duplicates)],
        ],
    )

    position_rows = lambda positions: [  # noqa: E731 - keeps the sections below flat.
        [_display_name(p), _format_quantity(p.quantity), p.unit or _BLANK]
        for p in positions
    ]
    # Раздел есть только при таких парах и всегда целиком: его проверяют глазами.
    if report.word_pairs:
        lines += _render_table(
            "Сошлись с точностью до падежа и опечатки",
            ("Наименование эталона", "Наименование результата", "Количество эталона", "Количество результата"),
            [
                [
                    _display_name(item.gold),
                    _display_name(item.pred),
                    _format_quantity(item.gold.quantity),
                    _format_quantity(item.pred.quantity),
                ]
                for item in report.word_pairs
            ],
            None,
        )
    lines += _render_table(
        "Не найдено",
        ("Наименование", "Количество", "Единица"),
        position_rows(report.missed),
        max_rows,
    )
    lines += _render_table(
        "Лишние позиции",
        ("Наименование", "Количество", "Единица"),
        position_rows(report.extras),
        max_rows,
    )
    lines += _render_table(
        "Расхождения по количеству",
        ("Наименование эталона", "Количество эталона", "Количество результата", "Score"),
        [
            [
                _display_name(item.gold),
                _format_quantity(item.gold.quantity),
                _format_quantity(item.pred.quantity),
                f"{item.score:.1f}",
            ]
            for item in report.quantity_mismatches
        ],
        max_rows,
    )

    return "\n".join(lines).rstrip() + "\n"
