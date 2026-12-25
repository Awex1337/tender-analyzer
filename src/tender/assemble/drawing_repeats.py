"""Повторы внутри одного тома: таблица на чертеже повторяет ведомость из текстовой части.

В одном PDF лежат и сводная ведомость тома, и чертежи со своими спецификациями. Чертёж
показывает те же изделия ещё раз, часто на один комплект. Такая строка чертежа отдельной
потребностью не считается: она становится ещё одним источником строки ведомости.

Сравниваются только чертёж с ведомостью. Два чертежа или два раздела текста могут описывать
одинаковые изделия в разных местах, поэтому между собой они не объединяются.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass

from tender.assemble.compare import quantity_variants
from tender.schema import Position
from tender.sites import differ
from tender.word_match import NameParts, WordMatch, compare_names, split_name

__all__ = ["fold_drawing_repeats"]

# Чертёж повторяет ведомость, когда в ней нашлись хотя бы столько строк таблицы и такая их доля.
_MIN_ROWS = 3
_MIN_SHARE = 0.5

# Допуск расхождения количества.
_TOLERANCE = 0.001

# Второе количество строки: «шт. / кг» пишут через дробь, разбор кладёт его в примечание.
_OTHER_QTY_RE = re.compile(r"то же количество: ([\d.]+(?:e[+-]?\d+)?) (\S+)")

# Номер по каталогу, иногда с изготовителем: «12345», «12345 ABC».
_ARTICLE_RE = re.compile(r"(\d{5,})[a-zа-я]{0,3}")

# Обозначение на схеме («QF1, QF2», «KM1»): место аппарата, а не его марка.
_SCHEME_LABEL_RE = re.compile(
    r"(?:Q[FSW]?|QSF|K[AMLVT]|T[AV]|F[UV]|S[ABF]|H[LA]|X[TS]|E[LK]|GB)\d+(?:\.\d+)?(?:-[A-Z]*\d+)?"
)

# Типографские дефисы: на чертеже «АБ‐7», в ведомости «АБ-7».
_HYPHEN_RE = re.compile(r"[\u2010-\u2015\u2212]")

# Знак размера с пробелами: «3 х 7».
_SIZE_SIGN_RE = re.compile(r"(?<=\d)\s*[xх×*]\s*(?=\d)", re.IGNORECASE)

# Короче этого название слишком общее, чтобы узнать по нему более длинное: «болт».
_MIN_COMMON_WORDS = 2


@dataclass
class _Row:
    """Строка таблицы с разобранным названием."""

    position: Position
    index: int
    words: tuple[str, ...]
    name_codes: frozenset[str]
    mark_codes: frozenset[str]
    # Коды из примечания: каталожный номер, стандарт.
    note_codes: frozenset[str]
    amounts: list[tuple[float, str | None]]

    @property
    def codes(self) -> frozenset[str]:
        """Все коды изделия: из названия и из графы марки."""
        return self.name_codes | self.mark_codes


@dataclass
class _Link:
    """Строка чертежа и строка ведомости, которую она повторяет."""

    row: _Row
    target: _Row
    # Количество то же; иначе на чертеже меньше: «на один комплект».
    equal: bool
    # Чем меньше, тем ближе названия.
    distance: tuple[int, ...] = ()


def _amounts(position: Position) -> list[tuple[float, str | None]]:
    """Количество строки во всех единицах, в которых оно записано."""
    amounts = quantity_variants(position)
    if position.quantity is not None:
        for value, unit in _OTHER_QTY_RE.findall(position.note or ""):
            amounts.append((float(value), unit.strip(".,;")))
    return amounts


def _parts(text: str | None) -> NameParts:
    return split_name(_HYPHEN_RE.sub("-", text or ""))


def _is_scheme_mark(mark: str | None) -> bool:
    """True, когда в графе марки только обозначения аппаратов на схеме."""
    labels = [label for label in re.split(r"[\s,;]+", _HYPHEN_RE.sub("-", mark or "")) if label]
    return bool(labels) and all(_SCHEME_LABEL_RE.fullmatch(label) for label in labels)


def _parsed(position: Position, index: int) -> _Row:
    name = _parts(position.name)
    mark = _parts(None if _is_scheme_mark(position.mark) else position.mark)
    note = _parts(f"{position.note or ''} {position.gost or ''}")
    return _Row(
        position=position,
        index=index,
        words=name.words,
        name_codes=name.codes,
        mark_codes=mark.codes,
        note_codes=note.codes,
        amounts=_amounts(position),
    )


def _same_units(left: str | None, right: str | None) -> bool:
    return left is None or right is None or left == right


def _equal_amounts(row: _Row, target: _Row) -> bool:
    return any(
        _same_units(unit, other_unit) and abs(value - other) <= _TOLERANCE * max(value, other)
        for value, unit in row.amounts
        for other, other_unit in target.amounts
    )


def _smaller_amount(row: _Row, target: _Row) -> bool:
    """True, когда на чертеже меньше, чем в ведомости, в одной и той же единице."""
    own, other = row.position, target.position
    if own.quantity is None or other.quantity is None or not _same_units(own.unit, other.unit):
        return False
    return 0 < own.quantity < other.quantity


def _compare_words(row: _Row, target: _Row) -> WordMatch | None:
    """Сравнить только слова названий; коды проверяются отдельно."""
    empty: frozenset[str] = frozenset()
    return compare_names(NameParts(empty, row.words), NameParts(empty, target.words))


def _nested(left: frozenset[str], right: frozenset[str]) -> bool:
    return left <= right or right <= left


def _articles(codes: frozenset[str]) -> set[str]:
    """Каталожные номера среди кодов, без приписанного изготовителя."""
    return {found.group(1) for code in codes if (found := _ARTICLE_RE.fullmatch(code))}


def _codes_known(row: _Row, target: _Row) -> bool:
    """True, когда все коды чертежа есть в строке ведомости или в её примечании.

    Каталожный номер не спорит с обозначением изделия («12345» и «АБ-7»), но два разных
    номера — разные изделия. Рядом с общим номером не важно и название изготовителя.
    """
    target_codes = target.codes | target.note_codes
    unknown = {code for code in row.codes - target_codes if not _ARTICLE_RE.fullmatch(code)}
    own, other = _articles(row.codes), _articles(target_codes)
    if own and other:
        if not own <= other:
            return False
        unknown = {code for code in unknown if any(char.isdigit() for char in code)}
    return not unknown


def _is_same_name(row: _Row, target: _Row, match: WordMatch) -> bool:
    """Одно ли это изделие, если количество у строк одинаковое."""
    same_codes = bool(row.codes) and row.codes == target.codes
    if match.unpaired and not same_codes:
        # Чертёж называет изделие короче ведомости, но не наоборот: лишнее слово уточняет.
        if len(set(row.words)) > len(set(target.words)):
            return False
    if match.unpaired and not row.codes and match.same + match.typos < _MIN_COMMON_WORDS:
        return False
    return (
        _nested(row.codes, target.codes)
        or _codes_known(row, target)
        or (row.name_codes == target.name_codes and _same_mark_text(row, target))
    )


def _same_mark_text(row: _Row, target: _Row) -> bool:
    """Одна и та же марка, разорванная переносом в узкой графе: «АБ-1 0» и «АБ-10»."""
    left, right = (
        re.sub(r"\s+", "", _HYPHEN_RE.sub("-", item.position.mark or "")) for item in (row, target)
    )
    return bool(left) and left == right


def _link(row: _Row, target: _Row) -> _Link | None:
    """Повторяет ли строка чертежа строку ведомости."""
    if differ(row.position.site, target.position.site):
        return None
    match = _compare_words(row, target)
    if match is None:
        return None
    distance = (match.unpaired, match.typos, len(row.codes ^ target.codes))
    if _equal_amounts(row, target):
        if _is_same_name(row, target, match):
            return _Link(row, target, equal=True, distance=distance)
        return None
    if match.unpaired or match.typos:
        return None
    # Дальше количество разное, поэтому название и коды должны совпасть полностью.
    same_item = bool(row.codes) and row.codes == target.codes
    if same_item and row.position.quantity == target.position.quantity:
        return _Link(row, target, equal=False, distance=distance)  # различается только единица
    if _smaller_amount(row, target) and _codes_known(row, target):
        return _Link(row, target, equal=False, distance=distance)
    return None


def _link_order(link: _Link) -> tuple:
    """Сначала одинаковые названия, среди них одинаковое количество."""
    return (link.distance[0] > 0, not link.equal, link.distance)


def _table_links(rows: list[_Row], targets: list[_Row]) -> list[_Link]:
    """Пары строк одной таблицы чертежа с ведомостью: каждая строка занята один раз."""
    found = [link for row in rows for target in targets if (link := _link(row, target))]
    found.sort(key=_link_order)
    links: list[_Link] = []
    while found:
        best = found[0]
        if links:
            # Среди равных ближе та строка ведомости, рядом с которой стоят уже найденные.
            ties = [link for link in found if _link_order(link) == _link_order(best)]
            best = min(
                ties,
                key=lambda link: min(abs(link.target.index - other.target.index) for other in links),
            )
        links.append(best)
        found = [
            link for link in found if link.row is not best.row and link.target is not best.target
        ]
    return links


def _new_codes(link: _Link) -> frozenset[str]:
    """Коды, которые есть только на чертеже."""
    return link.row.codes - link.target.codes - link.target.note_codes


def _designation(link: _Link) -> tuple[str, bool]:
    """Марка или размер с чертежа, которых нет в ведомости, и годятся ли они в графу марки."""
    # Пустую графу марки заполняет и то, что в ведомости стоит только в примечании.
    codes = _new_codes(link) if link.target.position.mark else link.row.codes - link.target.codes
    if not codes or _same_mark_text(link.row, link.target):
        return "", False
    position = link.row.position
    found = [position.mark] if position.mark and codes & link.row.mark_codes else []
    in_name = codes & link.row.name_codes
    if in_name:
        tokens = _SIZE_SIGN_RE.sub("х", position.name).split()
        text = " ".join(token.strip(",;:()«»\"") for token in tokens if _parts(token).codes & in_name)
        if not in_name <= _parts(text).codes:
            # Код из нескольких слов по одному слову не узнать: показывается всё название.
            return position.name, False
        found.insert(0, text)
    return " ".join(found), True


def _joined(main: Position, link: _Link) -> Position:
    """Строка ведомости, к которой присоединена строка чертежа."""
    row = link.row.position
    mark = main.mark
    designation, is_mark = _designation(link)
    details: list[str] = []
    if is_mark and not mark:
        mark = designation
    elif designation:
        details.append(designation)
    if not link.equal:
        details.append(f"{row.quantity:g} {row.unit or ''}".strip())
    note = main.note
    if details:
        added = f"на чертеже (с. {row.sources[0].page}): {', '.join(details)}"
        note = f"{note}; {added}" if note else added
    return main.model_copy(
        update={
            "sources": [*main.sources, *row.sources],
            "note": note,
            "mark": mark,
            "site": main.site or row.site,
        }
    )


def _volume_links(statement: list[_Row], drawings: list[_Row]) -> list[_Link]:
    """Все повторы одного тома."""
    by_table: dict[tuple, list[_Row]] = defaultdict(list)
    for row in drawings:
        source = row.position.sources[0]
        by_table[(source.page, source.table)].append(row)

    links: list[_Link] = []
    refined: dict[int, frozenset[str]] = {}
    for rows in by_table.values():
        found = _table_links(rows, statement)
        if len(found) < max(_MIN_ROWS, len(rows) * _MIN_SHARE):
            continue
        for link in found:
            # Два чертежа уточняют общее название по-разному: второе изделие остаётся отдельно.
            codes = _new_codes(link)
            if codes and not _nested(codes, refined.setdefault(link.target.index, codes)):
                continue
            links.append(link)
    return links


def fold_drawing_repeats(positions: list[Position]) -> tuple[list[Position], int]:
    """Присоединить строки чертежей к строкам ведомости того же PDF.

    Количество остаётся из ведомости. Чертёж добавляется в источники, а если количество на
    нём другое, оно записывается в примечание. Марка, которой нет в ведомости, берётся с
    чертежа. Входные позиции не изменяются.

    Args:
        positions: Позиции после чистки и раскрытия узлов.

    Returns:
        Позиции без повторов и число присоединённых строк.
    """
    volumes: dict[str, tuple[list[_Row], list[_Row]]] = {}
    for index, position in enumerate(positions):
        if not position.sources or position.sources[0].table is None:
            continue
        source = position.sources[0]
        if source.page is None:
            continue
        volume = volumes.setdefault(source.file, ([], []))
        volume[source.drawing].append(_parsed(position, index))

    result: dict[int, Position] = dict(enumerate(positions))
    folded = 0
    for statement, drawings in volumes.values():
        if not statement or not drawings:
            continue
        for link in sorted(_volume_links(statement, drawings), key=lambda item: item.row.index):
            result[link.target.index] = _joined(result[link.target.index], link)
            del result[link.row.index]
            folded += 1
    return list(result.values()), folded
