"""Сборка узловых конструкций перечня: умножение строк на число узлов и агрегация металла.

Модуль работает только с уже разобранными позициями: он группирует их по страницам
PDF, находит заголовки узлов и либо умножает количества строк, либо сворачивает
металл узла в одну позицию.
"""

from __future__ import annotations

import re
from collections import defaultdict

from tender.assemble.compare import mass_kg
from tender.normalize import norm_text
from tender.schema import Category, NodeDetail, Position, RejectedPosition

__all__ = ["apply_nodes"]

# Максимальная длина имени, в котором ещё ищется код узла.
_MAX_NAME_LEN = 80

# Код узла: «Р-1», «Б-12», но не «Б-1,6» и не часть слова.
_NODE_CODE_RE = re.compile(r"(?<![а-яa-z0-9])([а-я]{1,3}-\d+)(?!\d|[.,]\d)")

# Итоговые строки: их количество не умножается.
_TOTAL_RE = re.compile(
    r"(?i)(?<![а-яё])(?:итого|всего|общ(?:ий|ая|ее|его)\s+(?:объ?[её]м|масса|количество|длина))(?![а-яё])"
)

# Допуск расхождения массы узла.
_MASS_TOLERANCE = 0.01

# Точность округления количеств.
_QTY_DECIMALS = 6

# Минимальный ненулевой округлённый результат: ниже него количество не опускается.
_MIN_QTY = 10.0**-6

# Причина отклонения заголовка узла.
_HEADING_REASON = "заголовок узла"

# Замечание о несошедшейся массе узла.
_MASS_NOTE = "масса узла не сошлась"


def _round_qty(value: float) -> float:
    """Округлить количество не грубее шести знаков после запятой.

    Ненулевое количество не должно округляться в ноль: «0,0000004 × 3» -> ``0,000001``.
    """
    rounded = round(value, _QTY_DECIMALS)
    if rounded == 0.0 and value != 0.0:
        return _MIN_QTY if value > 0.0 else -_MIN_QTY
    return rounded


def _node_code(position: Position) -> str | None:
    """Код узла в имени позиции или ``None``.

    Ищется ровно одно совпадение в нормализованном имени короткой позиции:
    «Рама Р-1, горячий цинк» -> ``р-1``, «Брус Б-1,6» -> ``None``.
    """
    name = position.name
    if not name or len(name) > _MAX_NAME_LEN:
        return None
    matches = _NODE_CODE_RE.findall(norm_text(name))
    if len(matches) != 1:
        return None
    return matches[0]


def _is_total(position: Position) -> bool:
    """True для итоговых строк вроде «Итого объем» или «Всего масса»."""
    return bool(_TOTAL_RE.search(position.name))


def _page_key(position: Position) -> tuple[str, int] | None:
    """Ключ страницы PDF позиции или ``None``, если страница/файл неизвестны."""
    if not position.sources:
        return None
    source = position.sources[0]
    if source.page is None:
        return None
    return (source.file, source.page)


def _has_table(position: Position) -> bool:
    """True, когда у позиции задан номер таблицы: только такие позиции в странице."""
    return bool(position.sources) and position.sources[0].table is not None


def _group_pages(positions: list[Position]) -> dict[tuple[str, int], list[Position]]:
    """Сгруппировать позиции по страницам PDF, сохранив порядок таблиц и строк."""
    pages: dict[tuple[str, int], list[Position]] = defaultdict(list)
    for position in positions:
        key = _page_key(position)
        if key is not None and _has_table(position):
            pages[key].append(position)
    return pages


def _node_counts(
    pages: dict[tuple[str, int], list[Position]],
) -> dict[tuple[str, int], dict[str, float]]:
    """Число узлов для каждой страницы: код -> количество с другой страницы/документа."""
    counts: dict[tuple[str, int], dict[str, float]] = {}
    for key, rows in pages.items():
        found: dict[str, float] = {}
        for position in rows:
            code = _node_code(position)
            if code is None or position.quantity is None:
                continue
            quantity = position.quantity
            if quantity <= 0 or quantity != int(quantity):
                continue
            for other_key, other_rows in pages.items():
                if other_key == key:
                    continue
                for other in other_rows:
                    if _node_code(other) != code or other.quantity is None:
                        continue
                    if other.quantity > 0:
                        found[code] = other.quantity
                        break
                if code in found:
                    break
        counts[key] = found
    return counts


def _headings(
    rows: list[Position], counts: dict[str, float]
) -> list[tuple[int, str, float]]:
    """Индексы, коды и числа узлов заголовков страницы в порядке следования."""
    found: list[tuple[int, str, float]] = []
    for index, position in enumerate(rows):
        if position.quantity is not None:
            continue
        code = _node_code(position)
        if code is None:
            continue
        count = counts.get(code)
        if count is None:
            continue
        found.append((index, code, count))
    return found


def _heading_count(headings: list[tuple[int, str, float]], index: int) -> float | None:
    """Число узлов ближайшего заголовка выше строки, иначе число первого заголовка."""
    for position, _, count in reversed(headings):
        if position < index:
            return count
    if headings:
        return headings[0][2]
    return None


def _multiply(
    rows: list[Position], headings: list[tuple[int, str, float]]
) -> list[Position]:
    """Умножить количества строк на число узлов ближайшего заголовка сверху."""
    result: list[Position] = []
    for index, position in enumerate(rows):
        count = _heading_count(headings, index)
        if count is None or position.quantity is None or _is_total(position):
            result.append(position)
            continue
        code = next(
            (heading_code for position_index, heading_code, _ in headings if position_index < index),
            headings[0][1],
        )
        was = position.quantity
        copy = position.model_copy(deep=True)
        copy.quantity = _round_qty(was * count)
        if count > 1:
            copy.flags = [*copy.flags, "node_multiplied"]
            copy.note = f"на узел {code}: {was:g} × {count:g}"
        result.append(copy)
    return result


def _metal_total(rows: list[Position]) -> float | None:
    """Сумма «масса × количество» по строкам с известными массой и количеством."""
    total = 0.0
    for position in rows:
        if position.quantity is None:
            continue
        mass = mass_kg(position)
        if mass is None:
            continue
        total += mass * position.quantity
    return total


def _mass_matches(heading_mass: float, total: float | None) -> bool:
    """True, когда сумма масс строк расходится с массой заголовка не более чем на 1%."""
    if total is None or heading_mass <= 0.0:
        return False
    return abs(total - heading_mass) / heading_mass <= _MASS_TOLERANCE


def _metal_position(heading: Position, quantity: float) -> Position:
    """Позиция «Металл для: …» на месте заголовка узла."""
    metal = heading.model_copy(deep=True)
    metal.name = f"Металл для: {heading.name}"
    metal.quantity = _round_qty(quantity)
    metal.unit = "кг"
    metal.category = Category.MATERIAL
    metal.flags = [*metal.flags, "node_metal"]
    return metal


def _mass_note(position: Position) -> Position:
    """Копия позиции с замечанием о несошедшейся массе узла."""
    copy = position.model_copy(deep=True)
    note = f"{copy.note}; {_MASS_NOTE}" if copy.note else _MASS_NOTE
    copy.note = note
    return copy


def _process_page(
    rows: list[Position],
    counts: dict[str, float],
    kept: list[Position],
    rejected: list[RejectedPosition],
    details: list[NodeDetail],
) -> None:
    """Обработать одну страницу: умножить строки, собрать металл или отклонить заголовок."""
    headings = _headings(rows, counts)
    if not headings:
        kept.extend(rows)
        return

    multiplied = _multiply(rows, headings)
    bounds = [index for index, _, _ in headings] + [len(multiplied)]

    for number, (index, _, count) in enumerate(headings):
        heading = multiplied[index]
        body = multiplied[bounds[number] + 1 : bounds[number + 1]]
        heading_mass = mass_kg(heading)
        total = _metal_total(body)

        if heading_mass is None or not _mass_matches(heading_mass, total):
            if heading_mass is not None:
                for row in body:
                    kept.append(_mass_note(row))
            rejected.append(RejectedPosition(position=heading, reason=_HEADING_REASON))
            continue

        for row in body:
            details.append(
                NodeDetail(
                    node=heading.name,
                    count=count,
                    position=row.model_copy(deep=True),
                )
            )
        kept.append(_metal_position(heading, heading_mass * count))


def apply_nodes(
    positions: list[Position],
) -> tuple[list[Position], list[RejectedPosition], list[NodeDetail]]:
    """Применить узловую сборку к перечню позиций.

    Args:
        positions: Позиции перечня в исходном порядке.

    Returns:
        Кортеж ``(позиции, отклонённые позиции, детали узлов)``. Входные позиции
        не изменяются.
    """
    pages = _group_pages(positions)
    counts = _node_counts(pages)

    rejected: list[RejectedPosition] = []
    details: list[NodeDetail] = []

    processed: set[tuple[str, int]] = set()
    result: list[Position] = []
    for position in positions:
        key = _page_key(position)
        if key is None or not _has_table(position):
            result.append(position)
            continue
        if key in processed:
            continue
        processed.add(key)
        page_kept: list[Position] = []
        _process_page(pages[key], counts[key], page_kept, rejected, details)
        result.extend(page_kept)

    return result, rejected, details
