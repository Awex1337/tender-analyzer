"""Укрупнённый перечень на экране: какие строки видны, что раскрыто и чем это открыть."""

from __future__ import annotations

from collections.abc import Hashable, Sequence
from dataclasses import dataclass

import streamlit as st

from tender.review import needs_check
from tender.schema import Position
from tender.tree import Node, build_tree
from tender.ui.rows import Row
from tender.ui.style import count_text

__all__ = ["Fold", "TreeRow", "closed_all", "fold_labels", "open_all", "opened_keys", "toggle_clicked", "tree_rows"]


@dataclass(frozen=True, slots=True)
class Fold:
    """Место строки в дереве.

    Attributes:
        key: Ключ ветки; ``None`` у строк без состава и у вложенных.
        parts: Сколько строк входит.
        checks: Сколько из них требует проверки.
        kind: Состав изделия или размеры.
        opened: Раскрыта ли ветка.
        inside: Строка сама входит в другую.
        heading: Это только заголовок: в перечне такой позиции нет.
    """

    key: Hashable = None
    parts: int = 0
    checks: int = 0
    kind: str = "kit"
    opened: bool = False
    inside: bool = False
    heading: bool = False


@dataclass(frozen=True, slots=True)
class TreeRow:
    """Строка таблицы и её место в дереве."""

    row: Row
    fold: Fold


def _ident(row: Row) -> tuple[int | None, int | None]:
    return row.index, row.added_no


def _key(node: Node, rows: Sequence[Row]) -> Hashable:
    """Ключ ветки: не меняется, пока главная строка на месте."""
    if node.head is not None:
        return _ident(rows[node.head])
    return node.title, _ident(rows[node.children[0]])


def tree_rows(
    rows: list[Row], shown: list[Row], opened: set[Hashable]
) -> tuple[list[TreeRow], set[Hashable]]:
    """Строки укрупнённого перечня по порядку.

    Args:
        rows: Все строки части перечня.
        shown: Строки, которые прошли отбор. Найденная часть видна и в свёрнутой ветке,
            вместе со строкой, в которую она входит.
        opened: Ключи раскрытых веток.

    Returns:
        Видимые строки и ключи всех веток.
    """
    wanted = {_ident(row) for row in shown}
    filtered = len(shown) < len(rows)
    result: list[TreeRow] = []
    keys: set[Hashable] = set()
    for node in build_tree([row.position for row in rows]):
        key = _key(node, rows) if node.children else None
        if key is not None:
            keys.add(key)
        found = [i for i in node.children if filtered and _ident(rows[i]) in wanted]
        if filtered and not found and (node.head is None or _ident(rows[node.head]) not in wanted):
            continue
        fold = Fold(
            key=key,
            parts=len(node.children),
            checks=sum(needs_check(rows[i].position) for i in node.children),
            kind=node.kind,
            opened=key in opened,
            heading=node.head is None,
        )
        head = Row(None, None, Position(name=node.title)) if node.head is None else rows[node.head]
        result.append(TreeRow(head, fold))
        inside = node.children if fold.opened else found
        result.extend(TreeRow(rows[i], Fold(kind=node.kind, inside=True)) for i in inside)
    return result, keys


def fold_labels(rows: Sequence[TreeRow]) -> list[str]:
    """Надписи кнопок, которыми раскрывают ветки: «+ 14 частей»."""
    labels: list[str] = []
    for item in rows:
        fold = item.fold
        if fold.key is None:
            labels.append("")
            continue
        words = ("часть", "части", "частей") if fold.kind == "kit" else ("размер", "размера", "размеров")
        labels.append(f"{'−' if fold.opened else '+'} {count_text(fold.parts, *words)}")
    return labels


def _state_key(slug: str) -> str:
    return f"tree-open-{slug}"


def opened_keys(slug: str) -> set[Hashable]:
    """Раскрытые ветки тендера."""
    return st.session_state.setdefault(_state_key(slug), set())


def open_all(slug: str, keys: set[Hashable]) -> None:
    """Раскрыть все ветки."""
    st.session_state[_state_key(slug)] = set(keys)


def closed_all(slug: str) -> None:
    """Свернуть все ветки."""
    st.session_state[_state_key(slug)] = set()


def toggle_clicked(slug: str, key: str, rows: Sequence[TreeRow]) -> None:
    """Раскрыть или свернуть ветку, на кнопку которой нажали в таблице."""
    click = st.session_state.get(key)
    if click is None or click["row"] >= len(rows):
        return
    branch = rows[click["row"]].fold.key
    if branch is not None:
        st.session_state[_state_key(slug)] = opened_keys(slug) ^ {branch}
