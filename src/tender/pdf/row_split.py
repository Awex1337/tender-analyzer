"""Несколько количеств в одной ячейке: разделение строки таблицы на позиции.

Когда между строками спецификации нет линии, в одну полосу таблицы попадают две
позиции и больше. Числа на разной высоте — это разные количества, склеивать их в
одно число нельзя: «30» и «100» превращаются в «30 100».

Полоса делится, только если видно, что позиций столько же, сколько количеств
(:func:`split_columns`). Иначе она остаётся одной строкой, а таблица помечает её
как строку с несколькими количествами (:func:`quantity_lines`).
"""

from __future__ import annotations

import re

from tender.pdf.layout import Word, group_rows

__all__ = ["QTY_LINES_SEP", "has_quantity", "quantity_lines", "split_columns"]

#: Разделитель количеств разных строк: с ним числа не сливаются в одно.
QTY_LINES_SEP = " / "

#: Строка ячейки, целиком состоящая из количества: «30», «1 200», «2,5 м», «7 шт.*», «4 (запас)».
_QTY_LINE_RE = re.compile(
    r"\d+(?:[ \u00a0]\d{3})*(?:[.,]\d+)?"
    r"(?:\s*[^\W\d_][^\W\d_.]{0,6}\.?(?:\s?[^\W\d_]{1,5}\.?)?[23²³]?)?"
    r"\s*\**\s*(?:\([^)]*\))?\s*"
)

#: Доля высоты самой крупной строки, ниже которой число — индекс («м» и поднятая «3»), а не количество.
_INDEX_HEIGHT_SHARE = 0.75

#: Доля высоты, которой строки соседних колонок должны перекрываться, чтобы стоять на одном уровне.
_LEVEL_OVERLAP = 0.5

#: Слова, с которых начинается продолжение описания, а не новая позиция.
_TAIL_START_RE = re.compile(r"(?i)(?:гост|ост|ту|сто)\b")

#: Колонки, по которым видно начало позиции.
_TEXT_ROLES = ("name", "mark")

#: Колонки, где на каждую позицию приходится своя строка.
_COUNTED_ROLES = ("pos", "unit")

#: Знак переноса слова в конце строки.
_HYPHEN = "-"

Line = list[Word]


def _text(line: Line) -> str:
    """Текст строки ячейки: слова через пробел."""
    return " ".join(word.text for word in line).strip()


def _top(line: Line) -> float:
    """Верх строки ячейки."""
    return min(word.top for word in line)


def _bottom(line: Line) -> float:
    """Низ строки ячейки."""
    return max(word.bottom for word in line)


def _same_level(left: Line, right: Line) -> bool:
    """True, когда две строки ячеек стоят на одной высоте."""
    common = min(_bottom(left), _bottom(right)) - max(_top(left), _top(right))
    height = min(_bottom(left) - _top(left), _bottom(right) - _top(right))
    return common >= _LEVEL_OVERLAP * max(height, 0.1)


def has_quantity(text: str) -> bool:
    """True, когда текст целиком — количество, возможно с единицей измерения."""
    return bool(_QTY_LINE_RE.fullmatch(text.strip()))


def quantity_lines(words: list[Word]) -> list[Line]:
    """Строки ячейки количества, в каждой из которых стоит своё число.

    Мелкие числа (поднятые индексы и сноски) количеством не считаются.

    Args:
        words: Слова ячейки количества.

    Returns:
        Строки сверху вниз; больше одной строки — в ячейке несколько количеств.
    """
    lines = group_rows(words)
    if len(lines) < 2:
        return [line for line in lines if has_quantity(_text(line))]
    tallest = max(_bottom(line) - _top(line) for line in lines)
    return [
        line
        for line in lines
        if has_quantity(_text(line))
        and _bottom(line) - _top(line) >= tallest * _INDEX_HEIGHT_SHARE
    ]


def _at_level(lines: list[Line], level: Line) -> Line | None:
    """Строка колонки на высоте ``level`` или ``None``."""
    return next((line for line in lines if _same_level(line, level)), None)


def _starts_position(lines: list[Line], line: Line, certain: bool) -> bool:
    """True, когда строка описания похожа на начало позиции, а не на продолжение.

    Продолжение начинается со строчной буквы, цифры, знака или слова «ГОСТ» либо
    стоит после переноса. Если позиции пронумерованы (``certain``), годится любая строка.
    """
    if certain:
        return True
    text = _text(line)
    if not text[:1].isalpha() or text[0].islower() or _TAIL_START_RE.match(text):
        return False
    index = lines.index(line)
    return index == 0 or not _text(lines[index - 1]).endswith(_HYPHEN)


def _is_reliable(
    columns: list[list[Line]], roles: dict[str, int], levels: list[Line]
) -> bool:
    """True, когда видно, что позиций в полосе столько же, сколько количеств.

    Нужны оба признака:

    - номера позиций или единицы измерения стоят по одному на высоте каждого
      количества (единица может стоять и в самой ячейке количества);
    - на высоте каждого количества начинается наименование или обозначение, а выше
      первого количества описания нет.
    """

    def counted(role: str) -> bool:
        lines = columns[roles[role]] if role in roles else []
        return len(lines) == len(levels) and all(_at_level(lines, level) for level in levels)

    numbered = counted("pos")
    own_units = all(any(char.isalpha() for char in _text(level)) for level in levels)
    if not (numbered or own_units or any(counted(role) for role in _COUNTED_ROLES)):
        return False

    texts = [columns[roles[role]] for role in _TEXT_ROLES if role in roles]
    for lines in texts:
        if lines and _bottom(lines[0]) <= _top(levels[0]):
            return False
    for level in levels:
        starts = [(lines, line) for lines in texts if (line := _at_level(lines, level))]
        if not starts:
            return False
        if not all(_starts_position(lines, line, numbered) for lines, line in starts):
            return False
    return True


def _segments(lines: list[Line], levels: list[Line]) -> list[list[Line]]:
    """Разложить строки колонки по позициям: позиция идёт от своего количества до следующего."""
    result: list[list[Line]] = [[] for _ in levels]
    for line in lines:
        number = 0
        for index, level in enumerate(levels):
            if _same_level(line, level) or _top(line) >= _top(level):
                number = index
        result[number].append(line)
    return result


def _is_cut(segments: list[list[Line]]) -> bool:
    """True, когда граница позиций разрезала бы связный текст (примечание на несколько строк)."""
    return any(segment and _text(segment[0])[:1].islower() for segment in segments[1:])


def split_columns(
    columns: list[list[Word]], roles: dict[str, int]
) -> list[list[list[Word]]] | None:
    """Разделить полосу таблицы на позиции по строкам ячейки количества.

    Общее наименование («Кабель силовой» один раз на несколько марок) повторяется в
    каждой позиции. Текст прочих колонок, который граница разрезала бы посреди
    предложения, тоже достаётся всем позициям целиком.

    Args:
        columns: Слова полосы по колонкам таблицы.
        roles: Роли колонок: индекс колонки по роли.

    Returns:
        Слова колонок каждой позиции или ``None``, если количество одно либо
        надёжно разделить полосу нельзя.
    """
    qty_index = roles.get("qty")
    if qty_index is None or not 0 <= qty_index < len(columns):
        return None
    levels = quantity_lines(columns[qty_index])
    if len(levels) < 2:
        return None

    lines = [group_rows(words) for words in columns]
    if not _is_reliable(lines, roles, levels):
        return None

    keys = {roles[role] for role in ("qty", *_TEXT_ROLES, *_COUNTED_ROLES) if role in roles}
    name_index = roles.get("name")
    rows: list[list[list[Word]]] = [[] for _ in levels]
    for index, column in enumerate(lines):
        segments = _segments(column, levels)
        if index not in keys and _is_cut(segments):
            segments = [column for _ in levels]
        for number, segment in enumerate(segments):
            if index == name_index and not segment and number:
                rows[number].append(list(rows[number - 1][index]))
                continue
            rows[number].append([word for line in segment for word in line])
    return rows
