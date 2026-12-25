"""Проверка ответов модели кодом: разные марки и размеры не склеиваются."""

from __future__ import annotations

from collections import Counter

from tender.assemble.compare import _fire_class, compare_text, marks, numbers
from tender.schema import Position

from .data import PartAnswer


def _nested(left: Counter[str], right: Counter[str]) -> bool:
    """Все числа одной строки есть в другой."""
    return left <= right or right <= left


def why_different(left: Position, right: Position) -> str | None:
    """Почему две строки нельзя считать одним изделием; ``None`` — можно."""
    texts = compare_text(left), compare_text(right)
    fire = [_fire_class(text) for text in texts]
    if fire[0] and fire[1] and fire[0] != fire[1]:
        return "разное исполнение кабеля"
    (sizes_left, counts_left), (sizes_right, counts_right) = map(numbers, texts)
    if sizes_left and sizes_right and sizes_left != sizes_right:
        return "разные размеры"
    if not _nested(counts_left, counts_right):
        return "разные числа"
    marks_left, marks_right = marks(left), marks(right)
    if marks_left and marks_right and not marks_left & marks_right:
        return "разные марки"
    return None


def join_twins(
    pairs: list[tuple[int, int]], positions: list[Position]
) -> tuple[list[set[int]], dict[tuple[int, int], str]]:
    """Собрать пары в группы. Пара, из-за которой в группу попали бы разные изделия, отклоняется."""
    group_of: dict[int, set[int]] = {}
    blocked: dict[tuple[int, int], str] = {}
    for left, right in pairs:
        first = group_of.get(left, {left})
        second = group_of.get(right, {right})
        if first is second:
            continue
        reason = next(
            (
                found
                for a in sorted(first)
                for b in sorted(second)
                if (found := why_different(positions[a], positions[b]))
            ),
            None,
        )
        if reason:
            blocked[(left, right)] = reason
            continue
        joined = first | second
        for index in joined:
            group_of[index] = joined
    groups = {id(group): group for group in group_of.values()}
    return list(groups.values()), blocked


def keeper(group: set[int], positions: list[Position]) -> int:
    """Какая строка группы остаётся: с количеством, с большим числом мест, с полным названием."""
    return max(
        group,
        key=lambda index: (
            positions[index].quantity is not None,
            len(positions[index].sources),
            len(compare_text(positions[index])),
            -index,
        ),
    )


def check_parts(answers: list[PartAnswer]) -> None:
    """Отклонить изделия, которые стоят в составе самих себя."""
    product = {a.row: a.product_row for a in answers if a.product_row is not None}
    for answer in answers:
        seen = {answer.row}
        above = answer.product_row
        while above is not None and above not in seen:
            seen.add(above)
            above = product.get(above)
        if above is not None:
            answer.blocked = "изделие в составе самого себя"
