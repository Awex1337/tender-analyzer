"""Сравнение названий с точностью до падежа и опечатки в словах.

Название делится на слова и коды. Код — всё, что опознаёт изделие: марка, сечение,
число, латинское обозначение, тип из одной буквы. Коды обязаны совпасть все до одного,
прощается только написание обычных русских слов.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

from rapidfuzz.distance import OSA

from tender.normalize import _HOMOGLYPH_TABLE, norm_text
from tender.pdf.layout import fix_mojibake

__all__ = ["NameParts", "WordMatch", "compare_names", "is_typo", "same_word", "split_name"]

# Падежные и родовые окончания существительных, прилагательных и причастий.
_ENDINGS = tuple(
    "ыми ими ого его ому ему ых их ым им ый ий ой ая яя ое ее ую юю ые ие ом ем ою ею "
    "иями ями ами ией иям иях ев ов ье ии ей ям ам ах ях ию ью ия ья а е и й о у ы ь ю я".split()
)

# Основа короче этого не доказывает, что слова одинаковы.
_STEM_MIN_LEN = 3

# Беглая гласная перед последней согласной: «лоток» и «лотки», «крышек» и «крышка».
_FLEETING_VOWEL_RE = re.compile(r"(?<=[^аеиоуыэюя])[ое](?=[^аеиоуыэюя]$)")
_FLEETING_MIN_LEN = 5

# Опечатка прощается только в длинном слове и не в начале: «вводной» и «выводной» — разные слова.
_TYPO_MIN_LEN = 6
_TYPO_SAME_START = 3

# «к» в этом числе последних букв меняет слово: «полоса» и «полоска», «короба» и «коробка».
_SUFFIX_TAIL = 4

# Слова короче трёх букв — предлоги, но отрицание меняет смысл.
_WORD_MIN_LEN = 3
_NEGATIONS = frozenset({"не", "без", "кроме"})

# Знак размера между цифрами, дробная запятая, единица через пробел от числа.
_SIZE_SIGN_RE = re.compile(r"(?<=\d)\s*[xх×*]\s*(?=\d)", re.IGNORECASE)
_DECIMAL_COMMA_RE = re.compile(r"(?<=\d),(?=\d)")
_UNIT_AFTER_NUMBER_RE = re.compile(r"(?<=\d)\s+(?=[^\W\d_]{1,3}[23²³]?(?![^\W_]))")

# Всё, что разделяет слова и коды; дефис и точка внутри кода остаются.
_SEPARATORS_RE = re.compile(r"[\s,;:«»\"“”=()/№]+")

_CODE_CHARS = _HOMOGLYPH_TABLE | str.maketrans("²³", "23")


@dataclass(frozen=True)
class NameParts:
    """Название, разложенное на слова и коды."""

    codes: frozenset[str]
    # Все слова по порядку, вместе с предлогами и обрывками: «перего-родка» — два слова.
    words: tuple[str, ...]


@dataclass(frozen=True)
class WordMatch:
    """Чем сошлись два названия с одинаковыми кодами."""

    # Слова, одинаковые с точностью до окончания, и слова с опечаткой.
    same: int
    typos: int
    # Слова более длинного названия, которых нет в коротком.
    unpaired: int


def split_name(text: str) -> NameParts:
    """Разложить название на коды и слова."""
    text = fix_mojibake(text)
    text = _DECIMAL_COMMA_RE.sub(".", _SIZE_SIGN_RE.sub("х", text))
    text = _UNIT_AFTER_NUMBER_RE.sub("", text)
    codes: set[str] = set()
    words: list[str] = []
    for index, raw in enumerate(_SEPARATORS_RE.split(text)):
        token = raw.strip(".-*")
        if not token:
            continue
        lowered = norm_text(token)
        if _is_code(token, lowered, first=index == 0):
            codes.add(lowered.translate(_CODE_CHARS))
            continue
        words += re.findall(r"[а-я]+", lowered)
    return NameParts(frozenset(codes), tuple(words))


def _is_code(token: str, lowered: str, first: bool) -> bool:
    """True для марки, числа, латинского обозначения и отдельной заглавной буквы."""
    if any(char.isdigit() for char in token) or re.search(r"[a-z]", lowered):
        return True
    # Одна заглавная буква в начале названия — предлог, дальше — тип изделия.
    if len(token) == 1:
        return token.isupper() and not first
    return sum(char.isupper() for char in token) >= 2


@lru_cache(maxsize=None)
def _stems(word: str) -> frozenset[str]:
    """Возможные основы слова: без окончания и без беглой гласной."""
    stems = {word} | {
        word[: -len(ending)]
        for ending in _ENDINGS
        if word.endswith(ending) and len(word) - len(ending) >= _STEM_MIN_LEN
    }
    return frozenset(stems) | {
        _FLEETING_VOWEL_RE.sub("", stem) for stem in stems if len(stem) >= _FLEETING_MIN_LEN
    }


def same_word(left: str, right: str) -> bool:
    """True, когда слова отличаются только окончанием."""
    return left == right or not _stems(left).isdisjoint(_stems(right))


def is_typo(left: str, right: str) -> bool:
    """True, когда длинные слова отличаются одной буквой (или двумя переставленными)."""
    if left[:_TYPO_SAME_START] != right[:_TYPO_SAME_START]:
        return False
    if _differ_by_suffix(left, right) or _differ_by_suffix(right, left):
        return False
    return any(
        OSA.distance(a, b, score_cutoff=1) <= 1
        for a in _stems(left)
        if len(a) >= _TYPO_MIN_LEN
        for b in _stems(right)
        if len(b) >= _TYPO_MIN_LEN
    )


def _differ_by_suffix(plain: str, suffixed: str) -> bool:
    """True, когда второе слово — первое с суффиксом «к»: это другое изделие, а не опечатка."""
    return any(
        suffixed[index] == "к" and same_word(plain, suffixed[:index] + suffixed[index + 1 :])
        for index in range(len(suffixed) - _SUFFIX_TAIL, len(suffixed))
    )


def _join_torn(words: tuple[str, ...], other: tuple[str, ...]) -> list[str]:
    """Собрать слова, разорванные дефисом или пробелом, если целиком они есть в другом названии.

    «двухстворча-тый» и «двух створчатый» — одно слово. Служебные слова и повторы убираются.
    """
    whole = {*other, *(a + b for a, b in zip(other, other[1:]))}
    joined: dict[str, None] = {}
    index = 0
    while index < len(words):
        word = words[index]
        pair = words[index : index + 2]
        if (
            len(pair) == 2
            and len("".join(pair)) >= _TYPO_MIN_LEN
            and not any(same_word(part, known) for part in pair for known in other)
            and any(same_word("".join(pair), known) for known in whole)
        ):
            word = "".join(pair)
            index += 1
        if len(word) >= _WORD_MIN_LEN or word in _NEGATIONS:
            joined[word] = None
        index += 1
    return list(joined)


def compare_names(left: NameParts, right: NameParts) -> WordMatch | None:
    """Сравнить названия или вернуть ``None``, когда они о разном.

    Коды должны совпасть полностью, у каждого слова короткого названия должна найтись
    своя пара в длинном. Отрицание без пары делает названия разными.
    """
    if left.codes != right.codes:
        return None
    short, long = sorted(
        (_join_torn(left.words, right.words), _join_torn(right.words, left.words)), key=len
    )
    if not short:
        return None
    free = list(long)
    unmatched: list[str] = []
    for word in short:
        pair = next((other for other in free if same_word(word, other)), None)
        if pair is None:
            unmatched.append(word)
        else:
            free.remove(pair)
    # Опечатки ищутся после точных пар, чтобы не занять чужое слово.
    for word in unmatched:
        pair = next((other for other in free if is_typo(word, other)), None)
        if pair is None:
            return None
        free.remove(pair)
    if _NEGATIONS.intersection(free):
        return None
    return WordMatch(same=len(short) - len(unmatched), typos=len(unmatched), unpaired=len(free))
