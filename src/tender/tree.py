"""Перечень деревом: изделие с составом и общее название с размерами под ним.

Строки не удаляются и не складываются: каждая стоит в дереве ровно один раз. Во что строка
входит, сказано при чтении документа (:mod:`tender.extract.branches`), здесь ищется главная
строка в готовом перечне.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from tender.schema import Branch, Position
from tender.sites import differ

__all__ = ["Node", "build_tree"]

#: Под одним заголовком сворачиваются хотя бы столько строк: одну прятать незачем.
_MIN_UNDER_TITLE = 2

_Place = tuple[str, int | None, int | None]


@dataclass(slots=True)
class Node:
    """Строка верхнего уровня.

    Attributes:
        head: Номер главной строки в перечне; ``None``, если главная строка — только заголовок.
        title: Заголовок, когда главной строки в перечне нет.
        kind: Состав изделия или размеры.
        children: Номера строк, которые входят, в порядке перечня.
    """

    head: int | None
    title: str = ""
    kind: str = "kit"
    children: list[int] = field(default_factory=list)

    @property
    def rows(self) -> list[int]:
        """Номера всех строк ветки, главная первой."""
        return ([] if self.head is None else [self.head]) + self.children


def _places(positions: Sequence[Position]) -> tuple[dict[_Place, list[int]], dict[_Place, list[int]]]:
    """Какие строки перечня стоят на месте: по первому источнику и по любому."""
    first: dict[_Place, list[int]] = {}
    every: dict[_Place, list[int]] = {}
    for index, position in enumerate(positions):
        for number, source in enumerate(position.sources):
            place = (source.file, source.table, source.row)
            if number == 0:
                first.setdefault(place, []).append(index)
            every.setdefault(place, []).append(index)
    return first, every


def _roots(parents: dict[int, int]) -> dict[int, int]:
    """Самая внешняя главная строка для каждой вложенной; строки по кругу остаются отдельными."""
    roots: dict[int, int] = {}
    for index in parents:
        seen = {index}
        root = index
        while root in parents:
            root = parents[root]
            if root in seen:
                break
            seen.add(root)
        else:
            roots[index] = root
    return roots


def build_tree(positions: Sequence[Position]) -> list[Node]:
    """Разложить перечень по веткам.

    Args:
        positions: Строки одной части перечня по порядку.

    Returns:
        Строки верхнего уровня в порядке перечня. Ветка без главной строки стоит там, где
        была её первая строка.
    """
    first, every = _places(positions)
    parents: dict[int, int] = {}
    titled: dict[tuple, list[int]] = {}
    for index, position in enumerate(positions):
        branch = position.branch
        if branch is None or not position.sources:
            continue
        place = (position.sources[0].file, branch.table, branch.row)
        heads = [] if branch.kind != "kit" else first.get(place) or every.get(place, [])
        head = next((i for i in heads if i != index and not differ(position.site, positions[i].site)), None)
        if head is not None:
            parents[index] = head
        else:
            titled.setdefault((place, branch.kind, position.site), []).append(index)

    roots = _roots(parents)
    children: dict[int, list[int]] = {}
    for index, root in roots.items():
        children.setdefault(root, []).append(index)

    # Строка, которая сама стоит под заголовком и держит состав, остаётся главной.
    groups: dict[int, Node] = {}
    for rows in titled.values():
        rows = [index for index in rows if index not in children]
        if len(rows) < _MIN_UNDER_TITLE:
            continue
        branch: Branch = positions[rows[0]].branch
        groups[rows[0]] = Node(head=None, title=branch.title, kind=branch.kind, children=rows)
    grouped = {index for node in groups.values() for index in node.children}

    nodes: list[Node] = []
    for index in range(len(positions)):
        if index in groups:
            nodes.append(groups[index])
        elif index not in roots and index not in grouped:
            nodes.append(Node(head=index, children=sorted(children.get(index, []))))
    return nodes
