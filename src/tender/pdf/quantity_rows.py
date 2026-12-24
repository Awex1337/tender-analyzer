"""Строки с единицей и количеством на листе PDF, как их видно без шапки таблицы.

Таблицы читаются от шапки: нашлись «Наименование» и «Кол.» — читаются строки под ними.
Лист без шапки или строка, которую шапка захватила в себя, так не видны. Здесь строки
ищутся с другой стороны: по графе единиц («шт.», «м», «компл.») и числу рядом.
Результат нужен только для контроля полноты: позиции из этих строк не создаются.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from tender.pdf.layout import PageLayout, Rule, Word, group_rows
from tender.pdf.row_split import has_quantity
from tender.pdf.table import join_lines

__all__ = ["SheetRow", "is_amount", "is_quantity_row", "is_unit", "quantity_rows", "uncovered"]

#: Единицы закупки. Редкие и похожие на обычные слова («блок», «лист», «узел») сюда не входят.
_UNIT = (
    r"(?:шт(?:ук)?|компл(?:ект)?|к-т|п\.?м|м\.?п|пог\.?м|м[23²³]?|кв\.?м|куб\.?м|км|кг|тн?|л"
    r"|уп(?:ак)?|пар[аы]?|рул(?:он)?|набор|бухт[аы]?)\.?"
)
_UNIT_RE = re.compile(rf"{_UNIT}(?:/{_UNIT})?/?")

#: «10 шт.» одной ячейкой. Число с дробной частью и «кг» — обычно масса в примечании.
_AMOUNT_RE = re.compile(r"\d[\d ]*(?:шт|компл|к-т)\.?")

#: Числа через дробь: «2 / 1,5» при единице «м2 / кг», «- / 19».
_PAIR_RE = re.compile(r"[-–—\d.,\s]*/\s*\d[\d.,\s]*(?:/\s*)?")

#: Латинские двойники русских букв: единицу «м» часто набирают латиницей.
_LATIN = str.maketrans("KkMmTt", "КкМмТт")

#: Просвет между словами (pt), с которого начинается соседняя графа, если линий нет.
_CELL_GAP = 8.0

#: Самая высокая строка таблицы (pt): выше — это уже не строка, а поле чертежа.
_MAX_ROW = 260.0

#: Линия строки не короче этого (pt): короткие отрезки обводят слово или закрашенный кусок ячейки.
_MIN_LINE = 150.0

#: Доля высоты строки, которую проходит граница графы.
_BORDER_SHARE = 0.8

#: Границ граф в строке: у названия, единицы и количества их четыре.
_MIN_BORDERS = 4

#: Точность совпадения линий (pt).
_EPS = 2.0

#: Графа единиц без линий: столько строк подряд должны стоять друг под другом.
_MIN_ALIGNED = 3

#: Отклонение середины единицы от середины графы (pt).
_ALIGN_EPS = 12.0

#: Доля слов строки, которая должна найтись в строке таблицы, чтобы считать её прочитанной.
_COVERED_SHARE = 0.6

#: Во столько раз слитая строка таблицы длиннее одной строки листа, которую она содержит.
_MERGED_LENGTH = 1.5

_TOKEN_RE = re.compile(r"[a-zа-яё0-9]{2,}")


@dataclass(frozen=True, slots=True)
class SheetRow:
    """Строка листа с единицей и количеством.

    Attributes:
        text: Текст ячеек строки через « | ».
        top: Верх строки на листе.
    """

    text: str
    top: float


def is_unit(text: str) -> bool:
    """True, когда ячейка целиком — единица измерения или две через дробь."""
    value = re.sub(r"\s+", "", text.translate(_LATIN).lower())
    return bool(_UNIT_RE.fullmatch(value))


def _letters(text: str) -> int:
    """Сколько букв в самом длинном слове текста."""
    return max((len(word) for word in re.findall(r"[^\W\d_]+", text)), default=0)


def is_amount(text: str) -> bool:
    """True, когда ячейка — количество без единицы: «12», «1 200», «- / 19»."""
    value = text.strip()
    return bool(_PAIR_RE.fullmatch(value)) or (has_quantity(value) and _letters(value) == 0)


def is_quantity_row(cells: list[str]) -> bool:
    """True, когда в ячейках есть название, единица и количество рядом с ней.

    Args:
        cells: Ячейки строки слева направо; объединённая ячейка берётся один раз.
    """
    units = [index for index, cell in enumerate(cells) if is_unit(cell)]
    named = any(_letters(cell) >= 3 and not is_unit(cell) for cell in cells)
    if not named:
        return False
    # Первая графа — номер строки, количеством она быть не может.
    if any(
        0 < near < len(cells) and is_amount(cells[near])
        for index in units
        for near in (index + 1, index - 1)
    ):
        return True
    return any(_AMOUNT_RE.fullmatch(cell.strip().lower()) for cell in cells[1:])


def _long_lines(rules: list[Rule]) -> list[Rule]:
    """Линии, которые могут делить строки: куски, идущие встык, сложены в одну."""
    levels: list[list[Rule]] = []
    for rule in sorted(rules, key=lambda r: r.top):
        if levels and rule.top - levels[-1][0].top <= _EPS:
            levels[-1].append(rule)
        else:
            levels.append([rule])
    lines: list[Rule] = []
    for level in levels:
        joined: list[Rule] = []
        for rule in sorted(level, key=lambda r: r.x0):
            if joined and rule.x0 <= joined[-1].x1 + _EPS:
                joined[-1].x1 = max(joined[-1].x1, rule.x1)
            else:
                joined.append(rule.model_copy())
        lines.extend(line for line in joined if line.x1 - line.x0 >= _MIN_LINE)
    return lines


def _ruled_cells(
    layout: PageLayout, lines: list[Rule], word: Word, cache: dict[tuple[float, float, float], list[str]]
) -> tuple[float, list[str]] | None:
    """Верх и ячейки строки, нарисованной линиями вокруг слова, или ``None``.

    Args:
        layout: Разметка листа.
        lines: Длинные линии листа из :func:`_long_lines`.
        word: Слово внутри строки.
        cache: Уже собранные строки листа: слов в строке много, а собрать её нужно раз.
    """
    x, y = (word.x0 + word.x1) / 2, (word.top + word.bottom) / 2
    around = [line for line in lines if line.x0 - _EPS <= x <= line.x1 + _EPS]
    above = max((line for line in around if line.top <= y), key=lambda line: line.top, default=None)
    bottom = min((line.top for line in around if line.top > y), default=None)
    if above is None or bottom is None or bottom - above.top > _MAX_ROW:
        return None
    top, key = above.top, (above.top, bottom, above.x0)
    if key not in cache:
        cache[key] = _cells_between(layout, top, bottom, above.x0, above.x1)
    return (top, cache[key]) if cache[key] else None


def _cells_between(
    layout: PageLayout, top: float, bottom: float, left: float, right: float
) -> list[str]:
    """Ячейки между двумя линиями строки; пустой список, если граф меньше трёх."""
    bounds: list[float] = []
    for rule in sorted(layout.v_rules, key=lambda r: r.x0):
        crossed = min(rule.bottom, bottom) - max(rule.top, top)
        if crossed < (bottom - top) * _BORDER_SHARE or not left - _EPS <= rule.x0 <= right + _EPS:
            continue
        if not bounds or rule.x0 - bounds[-1] > _EPS:
            bounds.append(rule.x0)
    if len(bounds) < _MIN_BORDERS:
        return []
    words = [w for w in layout.words if top - 1 <= (w.top + w.bottom) / 2 <= bottom + 1]
    cells = []
    for x0, x1 in zip(bounds, bounds[1:]):
        inside = [w for w in words if x0 <= (w.x0 + w.x1) / 2 < x1]
        cells.append(join_lines([" ".join(w.text for w in line) for line in group_rows(inside)]))
    return cells


def _line_cells(line: list[Word]) -> list[str]:
    """Ячейки строки без линий: слова с широкими просветами между ними."""
    cells: list[list[Word]] = []
    for word in line:
        if cells and word.x0 - cells[-1][-1].x1 < _CELL_GAP:
            cells[-1].append(word)
        else:
            cells.append([word])
    return [" ".join(word.text for word in cell) for cell in cells]


def _row(cells: list[str], top: float) -> SheetRow:
    return SheetRow(text=" | ".join(cell for cell in cells if cell.strip()), top=top)


def quantity_rows(layout: PageLayout) -> list[SheetRow]:
    """Строки листа, где есть название, единица и количество, сверху вниз.

    На линиях строка берётся целиком между линиями. Без линий нужно, чтобы единицы
    нескольких строк стояли друг под другом: в обычном тексте такого не бывает.

    Args:
        layout: Разметка листа.
    """
    lines = _long_lines(layout.h_rules)
    cache: dict[tuple[float, float, float], list[str]] = {}
    found: dict[tuple[float, str], SheetRow] = {}
    loose: list[tuple[float, SheetRow]] = []
    for line in group_rows(layout.words):
        cells: list[str] | None = None
        for word in line:
            unit = is_unit(word.text)
            # «10шт» одним словом: единицы отдельно от числа в строке нет.
            if not unit and not _AMOUNT_RE.fullmatch(word.text.lower()):
                continue
            ruled = _ruled_cells(layout, lines, word, cache)
            if ruled is not None:
                if is_quantity_row(ruled[1]):
                    row = _row(ruled[1], ruled[0])
                    found.setdefault((round(row.top), row.text), row)
                continue
            if not unit:
                continue
            cells = _line_cells(line) if cells is None else cells
            if is_quantity_row(cells) and any(is_unit(cell) for cell in cells):
                loose.append(((word.x0 + word.x1) / 2, _row(cells, word.top)))
    for x, row in loose:
        if sum(abs(x - other) <= _ALIGN_EPS for other, _ in loose) >= _MIN_ALIGNED:
            found.setdefault((round(row.top), row.text), row)
    return sorted(found.values(), key=lambda row: row.top)


def uncovered(rows: list[SheetRow], texts: list[str]) -> list[SheetRow]:
    """Строки листа, которых нет среди строк прочитанных таблиц.

    Похожие строки отличаются одной маркой, поэтому строка таблицы отвечает за одну
    строку листа. Несколько строк закрывает только слитая: она содержит их целиком и
    заметно длиннее каждой. Повтор той же позиции в соседней таблице — другая строка.

    Args:
        rows: Строки листа из :func:`quantity_rows`.
        texts: Тексты строк прочитанных таблиц этого листа.
    """
    lowered = [text.lower() for text in texts]
    pairs = []
    for index, row in enumerate(rows):
        found = _TOKEN_RE.findall(row.text.lower())
        tokens = set(found)
        for number, text in enumerate(lowered):
            share = sum(token in text for token in tokens) / max(len(tokens), 1)
            if share >= _COVERED_SHARE:
                merged = share == 1 and len(_TOKEN_RE.findall(text)) >= _MERGED_LENGTH * len(found)
                pairs.append((share, index, number, merged))
    covered: set[int] = set()
    used: set[int] = set()
    for _, index, number, merged in sorted(pairs, key=lambda item: -item[0]):
        if index not in covered and (merged or number not in used):
            covered.add(index)
            used.add(number)
    return [row for index, row in enumerate(rows) if index not in covered]
