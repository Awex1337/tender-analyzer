"""Подсказка к ненайденной позиции книги: где у программы лежит похожая строка.

Сверка сводит позиции строго, поэтому часть ненайденных на деле прочитана: строка стоит
в работах, отсеяна или записана в книге другими словами. Здесь для каждой такой позиции
ищется самая похожая строка полного перечня. Это подсказка человеку: полнота, сверка и
сам перечень от неё не меняются.

Похожесть — это доля общих слов и кодов в обоих названиях. Чем реже слово встречается
в документах тендера, тем больше оно весит: «кабель» почти ничего не доказывает, марка
доказывает почти всё.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

from tender.edits import position_key
from tender.evaluate import _QTY_TAIL_RE, _TELLING_QTY, _WORK_STEMS, _same_supply
from tender.full_list import FullRow, State
from tender.normalize import _UNIT_CANONICALS, norm_text, norm_unit
from tender.review import name_with_mark
from tender.schema import Category, Position
from tender.word_match import _NEGATIONS, _stems, is_typo, split_name

__all__ = ["Hint", "find_hints"]

# Наименьшая похожесть, с которой строку стоит показать, и с которой названия считаются одинаковыми.
_MIN_SCORE = 0.45
_SURE_SHARE = 0.85

# Одно слово («контейнер», «кабель») есть во многих названиях: если из него состоит
# одно название, в другом оно должно быть заметной частью.
_ONE_WORD_SHARE = 0.4

# Прибавка за то же количество: редкое и обычное, вроде «2 шт».
_TELLING_BONUS = 0.2
_PLAIN_BONUS = 0.08

# Насколько верить слову с опечаткой, сокращению, однокоренному слову и коду без буквы.
_TYPO = 0.8
_ABBREVIATION = 0.7
_BARE_CODE = 0.6
_SAME_ROOT = 0.5

_ROOT_LEN = 5
_WORD_MIN_LEN = 3
_SERVICE_WORDS = frozenset("для или при под над что как его вид тип аналог".split())

# «шв.12»: слово сокращено точкой.
_ABBREVIATION_RE = re.compile(r"(?<![а-я])([а-я]{2,})\.")

# «7 К» и «7К» — один номер.
_TORN_NUMBER_RE = re.compile(r"(?<=\d) (?=[А-ЯA-Z](?![^\W_]))")

# Второе количество в конце названия с единицей впереди: «м2 3,5», «м.п. 120».
_UNIT_FIRST_TAIL_RE = re.compile(r"\s([^\W\d_][^\s()]*)\s+(\d+(?:[.,]\d+)?)\s*$")

_SIZE_RE = re.compile(r"\d+х\d")

# Строки, похожие с точностью до этого шага, считаются похожими одинаково, и показывается
# та, которую проще найти на экранах.
_SCORE_STEP = 0.05
_STATE_ORDER = (State.LISTED, State.JOB, State.DROPPED, State.UNREAD, State.JOINED)


@dataclass(frozen=True, slots=True)
class Hint:
    """Самая похожая строка для ненайденной позиции книги.

    Attributes:
        row: Строка полного перечня.
        sure: Названия совпали почти целиком, а числа, марки и отрицания — все до одного;
            иначе совпадение только возможное.
        taken: Строка перечня уже сошлась с другой позицией книги.
    """

    row: FullRow
    sure: bool
    taken: bool = False

    @property
    def comment(self) -> str:
        """Что ещё нужно знать о строке: почему её нет в перечне или с чем она сошлась."""
        return "Уже сошлась с другой позицией книги" if self.taken else self.row.reason

    @property
    def where(self) -> str:
        """Где лежит строка, словами для экрана."""
        place = _where(self.row)
        return f"Есть {place}" if self.sure else f"Возможно, {place}"


def _where(row: FullRow) -> str:
    if row.state is State.LISTED:
        return "в перечне"
    if row.state is State.JOB:
        return "в машинах" if row.position.category is Category.MACHINE else "в работах"
    if row.state is State.JOINED:
        return "в повторах"
    return "в не вошедших"


@dataclass(frozen=True, slots=True)
class _Name:
    """Название, разобранное для сравнения."""

    words: frozenset[str]
    codes: frozenset[str]
    abbreviations: frozenset[str]
    negations: frozenset[str]

    @property
    def tokens(self) -> frozenset[str]:
        return self.words | self.codes


def _tail_quantity(text: str) -> tuple[str, float, str] | None:
    """Название без количества в конце, само количество и его единица."""
    for pattern, number, unit in ((_QTY_TAIL_RE, 1, 2), (_UNIT_FIRST_TAIL_RE, 2, 1)):
        tail = pattern.search(text)
        if tail and tail.start() and (name := norm_unit(tail[unit])) in _UNIT_CANONICALS:
            return text[: tail.start()], float(tail[number].replace(",", ".")), name
    return None


def _parse(position: Position) -> tuple[_Name, list[Position]]:
    """Разобранное название и количества позиции: своё и дописанное в конец названия."""
    text = name_with_mark(position)
    amounts = [position]
    if tail := _tail_quantity(text):
        text, quantity, unit = tail
        amounts.append(Position(name=text, quantity=quantity, unit=unit))
    parts = split_name(_TORN_NUMBER_RE.sub("", text))
    name = _Name(
        words=frozenset(
            word for word in parts.words if len(word) >= _WORD_MIN_LEN and word not in _SERVICE_WORDS
        ),
        codes=frozenset(re.sub(r"[\W_]", "", code) for code in parts.codes)
        - {"", *_UNIT_CANONICALS},
        abbreviations=frozenset(_ABBREVIATION_RE.findall(norm_text(text))),
        negations=_NEGATIONS.intersection(parts.words),
    )
    return name, amounts


def _bare(code: str) -> str:
    """Код без одной-двух букв впереди: «с24» и «24», «ф108х4» и «108х4»."""
    return re.sub(r"^[^\W\d_]{1,2}(?=\d)", "", code)


def _same_code(left: str, right: str) -> bool:
    """Одно и то же число или марка; буква впереди бывает только у одного: «с24» и «б24» — разное."""
    if left == right:
        return True
    return _bare(left) == _bare(right) and (left == _bare(left)) != (right == _bare(right))


def _same_product(left: _Name, right: _Name) -> bool:
    """True, когда в названиях совпали все числа и марки и нет расхождения в отрицаниях.

    В длинном названии другой номинал почти не меняет долю общих слов, а изделие уже другое.
    """
    return left.negations == right.negations and all(
        any(_same_code(code, other) for other in theirs)
        for ours, theirs in ((left.codes, right.codes), (right.codes, left.codes))
        for code in ours
    )


def _same_tails(left: list[Position], right: list[Position]) -> bool:
    """True, когда количество из конца названия есть и у другой строки или повторяет своё.

    Иначе это характеристика («рулетка 5 м»), и по ней изделия разные.
    """
    return all(
        any(_same_supply(tail, item) for item in (own[0], *others))
        for own, others in ((left, right), (right, left))
        for tail in own[1:]
    )


class _Finder:
    """Строки полного перечня, подготовленные к поиску похожей."""

    def __init__(self, rows: Iterable[FullRow], extras: Iterable[Position]) -> None:
        free = {position_key(position) for position in extras}
        self.rows = list(rows)
        self._taken = [
            row.state is State.LISTED and position_key(row.position) not in free for row in self.rows
        ]
        parsed = [_parse(row.position) for row in self.rows]
        self.names = [name for name, _ in parsed]
        self._amounts = [amounts for _, amounts in parsed]
        self._known = Counter(token for name in self.names for token in name.tokens)
        self._by_stem: dict[str, set[str]] = defaultdict(set)
        self._by_start: dict[str, set[str]] = defaultdict(set)
        self._by_bare: dict[str, set[str]] = defaultdict(set)
        for word in {word for name in self.names for word in name.words}:
            for stem in _stems(word):
                self._by_stem[stem].add(word)
            self._by_start[word[:_WORD_MIN_LEN]].add(word)
        for code in {code for name in self.names for code in name.codes}:
            self._by_bare[_bare(code)].add(code)

    def _weight(self, token: str) -> float:
        return math.log((len(self.rows) + 2) / (self._known[token] + 1))

    def _alike(self, token: str, is_word: bool) -> dict[str, float]:
        """Слова и коды строк, похожие на ``token``, и насколько каждому верить."""
        found = {token: 1.0} if token in self._known else {}
        if not is_word:
            for code in self._by_bare.get(_bare(token), ()):
                if _same_code(token, code):
                    found.setdefault(code, _BARE_CODE)
            return found
        for stem in _stems(token):
            for word in self._by_stem.get(stem, ()):
                found[word] = 1.0
        for word in self._by_start.get(token[:_WORD_MIN_LEN], ()):
            if word in found:
                continue
            if is_typo(token, word):
                found[word] = _TYPO
            elif (
                min(len(token), len(word)) > _ROOT_LEN
                and token[:_ROOT_LEN] == word[:_ROOT_LEN]
                and token[:_ROOT_LEN] not in _WORK_STEMS
            ):
                found[word] = _SAME_ROOT
        return found

    def best(self, gold: Position) -> Hint | None:
        """Самая похожая строка или ``None``."""
        name, amounts = _parse(gold)
        alike = {token: self._alike(token, token in name.words) for token in name.tokens}
        weights = {
            token: min(
                (self._weight(other) for other, trust in found.items() if trust == 1.0),
                default=self._weight(token),
            )
            for token, found in alike.items()
        }
        total = sum(weights.values())
        if not total:
            return None
        found = []
        for number, (row, other) in enumerate(zip(self.rows, self.names)):
            shares = self._shares(name, alike, weights, other)
            if shares is None or _other_size(name.codes, other.codes):
                continue
            gold_share, row_share = shares[0] / total, shares[1]
            if len(alike) == 1 and row_share < _ONE_WORD_SHARE:
                continue
            if len(other.tokens) == 1 and gold_share < _ONE_WORD_SHARE:
                continue
            score = (gold_share + row_share) / 2 + _amount_bonus(amounts, row.position)
            if score < _MIN_SCORE:
                continue
            sure = (
                min(gold_share, row_share) >= _SURE_SHARE
                and _same_product(name, other)
                and _same_tails(amounts, self._amounts[number])
            )
            # Свободная строка перечня полезнее той, что уже сошлась с другой позицией книги.
            order = (_STATE_ORDER.index(row.state), self._taken[number])
            found.append((-round(score / _SCORE_STEP), order, -score, number, sure))
        if not found:
            return None
        *_, number, sure = min(found)
        return Hint(self.rows[number], sure, self._taken[number])

    def _shares(
        self,
        name: _Name,
        alike: dict[str, dict[str, float]],
        weights: dict[str, float],
        other: _Name,
    ) -> tuple[float, float] | None:
        """Вес найденного из позиции книги и доля найденного в строке."""
        tokens = other.tokens
        matched = 0.0
        used: dict[str, float] = {}
        for token, found in alike.items():
            pairs = {word: found[word] for word in found.keys() & tokens}
            if not pairs and token in name.words:
                pairs = {
                    short: _ABBREVIATION for short in other.abbreviations if token.startswith(short)
                }
            if not pairs:
                continue
            matched += max(pairs.values()) * weights[token]
            for word, trust in pairs.items():
                used[word] = max(trust, used.get(word, 0.0))
        whole = sum(map(self._weight, tokens))
        if not matched or not whole:
            return None
        found_in_row = sum(trust * self._weight(word) for word, trust in used.items() if word in tokens)
        return matched, found_in_row / whole


def _other_size(left: frozenset[str], right: frozenset[str]) -> bool:
    """True, когда сечения есть в обоих названиях, а общего среди них нет: изделия разные."""
    ours, theirs = ({_bare(code) for code in codes if _SIZE_RE.search(code)} for codes in (left, right))
    return bool(ours and theirs) and not ours & theirs


def _amount_bonus(amounts: list[Position], row: Position) -> float:
    """Прибавка, если количество строки совпало с одним из количеств позиции книги."""
    same = [item.quantity for item in amounts if item.quantity and _same_supply(item, row)]
    if not same:
        return 0.0
    telling = any(quantity >= _TELLING_QTY or not float(quantity).is_integer() for quantity in same)
    return _TELLING_BONUS if telling else _PLAIN_BONUS


def find_hints(
    missed: list[Position], rows: list[FullRow], extras: list[Position]
) -> list[Hint | None]:
    """Подсказка к каждой ненайденной позиции книги; ``None`` — похожей строки нет.

    Args:
        missed: Позиции книги, которых сверка не нашла.
        rows: Полный перечень (:func:`tender.full_list.load_full_rows`).
        extras: Строки перечня, которые не сошлись ни с одной позицией книги.
    """
    finder = _Finder(rows, extras)
    return [finder.best(position) for position in missed]
