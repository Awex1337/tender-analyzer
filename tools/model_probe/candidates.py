"""Какие вопросы задать модели: похожие строки разных документов и соседи по таблице."""

from __future__ import annotations

import re

from rapidfuzz import fuzz

from tender.assemble.compare import (
    compare_text,
    marks,
    quantities_agree,
    stems,
    sum_key,
)
from tender.schema import Position

from .data import PartQuestion, Row, TwinQuestion
from .guard import why_different

#: Похожесть слов, с которой пару стоит показать модели: без подтверждений и с ними.
_WORDS_MIN = 65.0
_WORDS_MIN_CONFIRMED = 40.0
#: Общая марка или равное количество поднимают пару в списке похожих.
_CONFIRMED_BONUS = 20.0
#: Одинаковые названия спрашивают первыми.
_SAME_NAME = 200.0
_MAX_OTHERS = 5
_MAX_ROWS = 20


def _places(position: Position) -> set[tuple]:
    """Откуда собрана строка: том PDF целиком, у Word и Excel — отдельная таблица или лист.

    Повторы внутри одного тома убирает правило, модель о них не спрашивают.
    """
    return {
        (source.file,) if source.page else (source.file, source.sheet, source.table)
        for source in position.sources
    }


def _words(row: Row) -> tuple[str, str]:
    """Слова названия с маркой и слова всего, что о строке известно."""
    name = compare_text(row.position)
    return stems(name), stems(f"{name} {row.position.note or ''} {row.text}")


def _score(left_row: Row, right_row: Row) -> float | None:
    """Насколько пара похожа; ``None`` — спрашивать незачем."""
    left, right = left_row.position, right_row.position
    if _places(left) & _places(right):
        return None
    if sum_key(left) == sum_key(right):
        return _SAME_NAME
    same_quantity = quantities_agree(left, right)
    # Разные размеры код всё равно не даст склеить, спрашивать есть смысл лишь при том же количестве.
    if not same_quantity and why_different(left, right):
        return None
    (left_name, left_all), (right_name, right_all) = _words(left_row), _words(right_row)
    words = max(
        fuzz.token_set_ratio(left_name, right_name),
        fuzz.token_sort_ratio(left_name, right_all),
        fuzz.token_sort_ratio(left_all, right_name),
    )
    confirmed = bool(marks(left) & marks(right)) + same_quantity
    if words < (_WORDS_MIN_CONFIRMED if confirmed else _WORDS_MIN):
        return None
    return words + _CONFIRMED_BONUS * confirmed


def twin_questions(rows: list[Row]) -> list[TwinQuestion]:
    """Для каждой строки — самые похожие строки других документов, каждая пара один раз."""
    best: dict[tuple[int, int], float] = {}
    for left in range(len(rows)):
        scored = []
        for right in range(len(rows)):
            if right == left:
                continue
            score = _score(rows[left], rows[right])
            if score is not None:
                scored.append((-score, right))
        for score, right in sorted(scored)[:_MAX_OTHERS]:
            best[(min(left, right), max(left, right))] = -score
    others: dict[int, list[int]] = {}
    for left, right in sorted(best):
        others.setdefault(left, []).append(right)
    return [
        TwinQuestion(row=row, others=found[start : start + _MAX_OTHERS])
        for row, found in others.items()
        for start in range(0, len(found), _MAX_OTHERS)
    ]


def _headings(rows: list[Row], chosen: list[int]) -> list[str]:
    """Разные заголовки над строками, в порядке появления."""
    return list(dict.fromkeys(rows[i].heading for i in chosen if rows[i].heading))


def part_questions(rows: list[Row]) -> list[PartQuestion]:
    """Строки одной таблицы подряд, у PDF — вместе с продолжением на следующих страницах."""
    ordered = sorted(
        (
            (source.file, source.sheet or "", source.page or 0, source.table or 0, source.row or 0),
            index,
        )
        for index, row in enumerate(rows)
        for source in row.position.sources[:1]
    )
    tables: list[list[int]] = []
    last = None
    for place, index in ordered:
        if last is None or not _continues(last, place):
            tables.append([])
        tables[-1].append(index)
        last = place
    questions = []
    for table in tables:
        for block in _split(rows, table):
            headings = _headings(rows, block)
            if len(block) > 1 or headings:
                questions.append(PartQuestion(rows=block, headings=headings))
    return questions


def _continues(last: tuple, place: tuple) -> bool:
    """Стоит ли строка в той же таблице или на соседней странице PDF."""
    if last[:2] != place[:2]:
        return False
    if place[2]:
        return place[2] - last[2] <= 1
    return last[3] == place[3]


def _split(rows: list[Row], chosen: list[int]) -> list[list[int]]:
    """Не больше двадцати строк в вопросе; резать по смене заголовка, если она есть."""
    blocks = []
    while len(chosen) > _MAX_ROWS:
        cut = next(
            (
                at
                for at in range(_MAX_ROWS, _MAX_ROWS // 2, -1)
                if rows[chosen[at]].heading != rows[chosen[at - 1]].heading
            ),
            _MAX_ROWS,
        )
        blocks.append(chosen[:cut])
        chosen = chosen[cut:]
    return [*blocks, chosen] if chosen else blocks


def short(text: str, limit: int) -> str:
    """Одна строка текста не длиннее ``limit``."""
    flat = re.sub(r"\s+", " ", text).strip()
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"
