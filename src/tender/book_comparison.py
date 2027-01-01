"""Строгое сравнение расчётных книг одного тендера, без записи результатов."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from itertools import combinations
from pathlib import Path

from tender.book_analysis import BookAnalysis, BookRow, analyze_book
from tender.normalize import exact_unit


class Relation(StrEnum):
    EQUAL = "Перечни равнозначны"
    SAME_ITEMS = "Одинаковый состав, различаются значения"
    LEFT_CONTAINS = "Первый перечень полностью включает второй"
    RIGHT_CONTAINS = "Второй перечень полностью включает первый"
    PARTIAL = "Перечни частично пересекаются"
    DISJOINT = "Совпадений не найдено"
    UNCERTAIN = "Равнозначность не подтверждена"
    UNAVAILABLE = "Полное сравнение невозможно"


class Change(StrEnum):
    QUANTITY = "Разные количества"
    UNKNOWN = "Количество не подтверждено"
    UNIT = "Разные единицы"
    NO_UNIT = "Единица не подтверждена"
    CUSTOMER = "Изменилась поставка заказчиком"
    PARAMETER = "Разные дополнительные параметры"
    NOTE = "Разные примечания"
    ADDED = "Есть только во второй книге"
    MISSING = "Есть только в первой книге"
    COUNT = "Изменилась кратность позиции"
    AMBIGUOUS = "Соответствие повторяющихся строк неоднозначно"


@dataclass(frozen=True)
class Difference:
    changes: tuple[Change, ...]
    left: tuple[BookRow, ...] = ()
    right: tuple[BookRow, ...] = ()


@dataclass(frozen=True)
class PairComparison:
    left: BookAnalysis
    right: BookAnalysis
    relation: Relation
    matches: tuple[tuple[BookRow, BookRow], ...] = ()
    differences: tuple[Difference, ...] = ()

    @property
    def identical(self) -> bool:
        return bool(self.left.sha256 and self.left.sha256 == self.right.sha256)


type Group = tuple[BookAnalysis, ...]


@dataclass(frozen=True)
class ComparisonReport:
    books: Group = ()
    copies: tuple[Group, ...] = ()
    groups: tuple[Group, ...] = ()
    pairs: tuple[PairComparison, ...] = ()
    selected: BookAnalysis | None = None
    options: Group = ()
    reasons: tuple[str, ...] = ()


def _items(book: BookAnalysis) -> dict[tuple, list[BookRow]]:
    """У разных объектов и разделов даже одинаковые строки в разных списках."""
    groups = defaultdict(list)
    for row in book.rows:
        p = row.position
        key = (
            p.name, p.mark, p.gost, p.characteristics, p.group, p.section,
            p.site, p.site_written, p.category, row.extra,
        )
        groups[key].append(row)
    return groups


def _unit(row: BookRow) -> str | None:
    raw = row.position.unit_raw
    return exact_unit(raw) or raw


def _values(row: BookRow) -> tuple | None:
    p = row.position
    unit = _unit(row)
    if p.quantity is None or unit is None:
        return None
    return p.quantity, unit, p.customer_supplied, p.note, row.parameters


def _changes(a: BookRow, b: BookRow) -> list[Change]:
    left, right = a.position, b.position
    changes = []
    if left.quantity is None or right.quantity is None:
        changes.append(Change.UNKNOWN)
    elif left.quantity != right.quantity:
        changes.append(Change.QUANTITY)
    if not left.unit_raw or not right.unit_raw:
        changes.append(Change.NO_UNIT)
    elif _unit(a) != _unit(b):
        changes.append(Change.UNIT)
    if left.customer_supplied != right.customer_supplied:
        changes.append(Change.CUSTOMER)
    if a.parameters != b.parameters:
        changes.append(Change.PARAMETER)
    if left.note != right.note:
        changes.append(Change.NOTE)
    return changes


def _compare_item(
    left: list[BookRow], right: list[BookRow], matches: list[tuple[BookRow, BookRow]]
) -> Difference | None:
    # Сначала расходуем по одному подтверждённому экземпляру каждого значения.
    available = defaultdict(deque)
    for index, row in enumerate(right):
        key = _values(row)
        if key is not None:
            available[key].append(index)
    used = set()
    a = []
    for row in left:
        key = _values(row)
        if key in available and available[key]:
            index = available[key].popleft()
            matches.append((row, right[index]))
            used.add(index)
        else:
            a.append(row)
    b = [row for i, row in enumerate(right) if i not in used]
    if not a and not b:
        return None

    changes = []
    if left and right and len(left) != len(right):
        changes.append(Change.COUNT)
    if not a or not b:
        changes.append(Change.MISSING if a else Change.ADDED)
    elif len(a) == len(b) == 1:
        changes.extend(_changes(a[0], b[0]))
    else:
        changes.append(Change.AMBIGUOUS)
    return Difference(tuple(changes), tuple(a), tuple(b))


def compare_pair(left: BookAnalysis, right: BookAnalysis) -> PairComparison:
    if not left.usable or not right.usable:
        return PairComparison(left, right, Relation.UNAVAILABLE)
    a, b = _items(left), _items(right)
    matches, differences = [], []
    for key in dict.fromkeys((*a, *b)):
        diff = _compare_item(a.get(key, []), b.get(key, []), matches)
        if diff:
            differences.append(diff)

    changes = {c for diff in differences for c in diff.changes}
    if not differences:
        relation = Relation.EQUAL if left.comparable and right.comparable else Relation.UNCERTAIN
    elif len(matches) == len(right.rows):
        relation = Relation.LEFT_CONTAINS
    elif len(matches) == len(left.rows):
        relation = Relation.RIGHT_CONTAINS
    elif not a.keys() & b.keys():
        relation = Relation.DISJOINT
    elif changes <= {Change.UNKNOWN, Change.NO_UNIT, Change.AMBIGUOUS}:
        relation = Relation.UNCERTAIN
    elif not changes & {Change.ADDED, Change.MISSING, Change.COUNT}:
        relation = Relation.SAME_ITEMS
    else:
        relation = Relation.PARTIAL
    return PairComparison(left, right, relation, tuple(matches), tuple(differences))


def compare_books(paths: Iterable[str | Path]) -> ComparisonReport:
    """Все входы по порядку путей. Первый путь представляет только доказанные дубли."""
    books = tuple(analyze_book(path) for path in sorted(map(Path, paths)))
    pairs = []
    representatives = {}
    for i, j in combinations(range(len(books)), 2):
        pair = compare_pair(books[i], books[j])
        pairs.append(pair)
        if pair.relation == Relation.EQUAL:
            representatives.setdefault(j, i)

    by_hash = defaultdict(list)
    for book in books:
        if book.sha256:
            by_hash[book.sha256].append(book)
    copies = tuple(tuple(group) for group in by_hash.values() if len(group) > 1)

    # Строгое равенство транзитивно. Неизвестные значения остаются в одиночных
    # группах, даже когда выбрать один из побайтовых дублей безопасно.
    by_version = defaultdict(list)
    for i, book in enumerate(books):
        if book.usable:
            by_version[representatives.get(i, i)].append(book)
    groups = tuple(tuple(group) for group in by_version.values())

    # Не предлагать владельцу выбирать между точными копиями одного файла.
    options: dict[str | None, BookAnalysis] = {}
    for group in groups:
        options.setdefault(group[0].sha256, group[0])
    candidates = tuple(options.values())
    selected = None
    reasons = []
    if not candidates:
        reasons.append("Нет пригодных расчётных книг.")
    if any(not book.usable and not book.auxiliary for book in books):
        reasons.append("Нужно проверить исключённые файлы — в них может быть часть расчёта.")
    if any(book.usable and book.sheets[0].review for book in books):
        reasons.append("Проверьте дополнительные данные и возможные пропуски перед ручным выбором.")
    elif len(groups) == 1 and not candidates[0].comparable:
        reasons.append("Проверьте неизвестные количества или единицы перед выбором.")
    if len(candidates) > 1:
        reasons.append("Нужно выбрать версию или уточнить, относятся ли книги к разным частям расчёта.")
        reasons.extend(dict.fromkeys(
            change.value for pair in pairs for diff in pair.differences for change in diff.changes
        ))
    if not reasons:
        selected, = candidates
        if len(groups) == 1 and len(groups[0]) == 1:
            reasons.append("Единственная пригодная книга.")
        elif len({book.sha256 for book in books if book.usable}) == 1:
            reasons.append("Пригодные файлы побайтово одинаковы.")
        else:
            reasons.append("Все пригодные перечни подтверждённо равнозначны.")
        if selected.sheets[0].warnings:
            reasons.append("Выбор файла не снимает предупреждения по количествам и единицам.")
    return ComparisonReport(
        books=books, copies=copies, groups=groups, pairs=tuple(pairs),
        selected=selected, options=candidates, reasons=tuple(reasons),
    )
