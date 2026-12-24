"""Строки таблицы с объединёнными ячейками: границы, которые проходят не через все графы.

Общее наименование пишут один раз на несколько марок, общее примечание — на несколько
позиций. Линия между такими позициями короче таблицы: через объединённую ячейку она не
проходит. Строка таблицы кончается там, где линия пересекает графу количества
(:func:`inner_tops`), а текст объединённой ячейки относится ко всем строкам, которые она
охватывает (:func:`split_by_tops`).

Заголовок раздела занимает строку целиком: вертикальных линий между названием и
количеством в ней нет (:func:`is_banner`).
"""

from __future__ import annotations

from tender.pdf.layout import Rule, Word

__all__ = ["drawn_borders", "inner_tops", "is_banner", "split_by_tops"]

#: Доля ширины графы, которую линия должна пройти, чтобы стать границей ячейки.
_CROSS_SHARE = 0.8

#: Линии ближе этого расстояния (pt) — одна граница, нарисованная дважды или кусками.
_SAME_TOP = 2.0

#: Минимальная высота строки между линиями (pt): ниже текст не помещается.
_MIN_ROW = 5.0


#: На таком расстоянии (pt) вертикальная линия ещё считается границей графы.
_BORDER_EPS = 3.0

#: Доля высоты строки, которую вертикальная линия должна пройти, чтобы разделить ячейки.
_BORDER_SHARE = 0.5


def _crosses(level: list[Rule], column: tuple[float, float]) -> bool:
    """True, когда отрезки одной высоты вместе проходят почти через всю графу."""
    x0, x1 = column
    covered = 0.0
    reached = x0
    for rule in level:
        left, right = max(rule.x0, reached), min(rule.x1, x1)
        if right > left:
            covered += right - left
            reached = right
    return covered >= (x1 - x0) * _CROSS_SHARE


def _levels(rules: list[Rule]) -> list[list[Rule]]:
    """Линии по высотам сверху вниз; на каждой высоте — слева направо."""
    levels: list[list[Rule]] = []
    for rule in sorted(rules, key=lambda item: item.top):
        if levels and rule.top - levels[-1][0].top <= _SAME_TOP:
            levels[-1].append(rule)
        else:
            levels.append([rule])
    return [sorted(level, key=lambda item: item.x0) for level in levels]


def inner_tops(
    rules: list[Rule],
    columns: list[tuple[float, float]],
    qty_index: int | None,
    top: float,
    bottom: float,
) -> list[tuple[float, frozenset[int]]]:
    """Границы строк внутри полосы ``top``–``bottom``, проходящие через графу количества.

    Args:
        rules: Горизонтальные линии листа.
        columns: Границы граф.
        qty_index: Индекс графы количества.
        top: Верх полосы.
        bottom: Низ полосы.

    Returns:
        Пары ``(высота линии, индексы граф, через которые она проходит)`` сверху вниз.
        Линия, которая не пересекает ни одной другой графы, границей не считается.
    """
    if qty_index is None or not 0 <= qty_index < len(columns):
        return []
    inside = [rule for rule in rules if top + _MIN_ROW < rule.top < bottom - _MIN_ROW]
    result: list[tuple[float, frozenset[int]]] = []
    for level in _levels(inside):
        height = level[0].top
        if not _crosses(level, columns[qty_index]):
            continue
        if result and height - result[-1][0] < _MIN_ROW:
            continue
        crossed = frozenset(index for index, column in enumerate(columns) if _crosses(level, column))
        if len(crossed) > 1:
            result.append((height, crossed))
    return result


def split_by_tops(
    columns: list[list[Word]], tops: list[tuple[float, frozenset[int]]]
) -> list[list[list[Word]]]:
    """Разложить слова полосы по строкам между линиями ``tops``.

    Слова графы попадают в ячейку между линиями, которые через эту графу проходят.
    Если линия графу не пересекает, ячейка общая: её слова повторяются в каждой строке.
    Строки, где кроме общих ячеек ничего нет, пропускаются.

    Args:
        columns: Слова полосы по графам.
        tops: Границы из :func:`inner_tops`.

    Returns:
        Слова граф каждой строки сверху вниз.
    """
    count = len(tops) + 1
    cells: list[list[list[Word]]] = []
    shared: list[list[bool]] = []
    for index, words in enumerate(columns):
        # Номер ячейки графы для каждой строки: он растёт, только когда линия графу пересекла.
        numbers = [0]
        for _, crossed in tops:
            numbers.append(numbers[-1] + (index in crossed))
        parts: list[list[Word]] = [[] for _ in range(numbers[-1] + 1)]
        for word in words:
            center = (word.top + word.bottom) / 2
            parts[numbers[sum(center > height for height, _ in tops)]].append(word)
        cells.append([parts[number] for number in numbers])
        shared.append([numbers.count(number) > 1 for number in numbers])
    return [
        [cells[index][row] for index in range(len(columns))]
        for row in range(count)
        if any(cells[index][row] and not shared[index][row] for index in range(len(columns)))
    ]


def drawn_borders(
    rules: list[Rule], columns: list[tuple[float, float]], top: float, bottom: float
) -> frozenset[int]:
    """Номера граф, правая граница которых нарисована в полосе ``top``–``bottom``.

    Левый край таблицы — номер ``-1``.
    """
    height = bottom - top
    edges = [(-1, columns[0][0]), *((index, right) for index, (_, right) in enumerate(columns))]
    return frozenset(
        index
        for index, right in edges
        if sum(
            max(0.0, min(rule.bottom, bottom) - max(rule.top, top))
            for rule in rules
            if abs(rule.x0 - right) <= _BORDER_EPS
        )
        >= height * _BORDER_SHARE
    )


def is_banner(borders: frozenset[int], usual: frozenset[int], name: int, qty: int) -> bool:
    """True для строки-заголовка: одна ячейка тянется от названия до количества.

    Args:
        borders: Границы, нарисованные в этой строке.
        usual: Границы, нарисованные в шапке таблицы.
        name: Индекс графы названия.
        qty: Индекс графы количества.

    Returns:
        ``False`` и для таблиц, где вертикальных линий нет вообще: там отсутствие
        границы ничего не говорит.
    """
    between = frozenset(range(min(name, qty), max(name, qty)))
    return between <= usual and not between & borders
