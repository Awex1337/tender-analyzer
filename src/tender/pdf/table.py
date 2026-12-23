"""Разметка таблиц листа: заголовки, колонки, роли и область таблицы.

Модуль работает только с разметкой страницы (:class:`~tender.pdf.layout.PageLayout`)
и не читает файлы: все функции чистые, поэтому их удобно проверять синтетическими
наборами слов и линий.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from pydantic import BaseModel, Field

from tender.pdf.clean import compact
from tender.pdf.layout import PageLayout, Rule, Word, group_lines, group_rows
from tender.pdf.row_split import QTY_LINES_SEP, has_quantity, quantity_lines, split_columns

__all__ = [
    "RawTable",
    "TableFrame",
    "compact",
    "detect_frames",
    "detect_roles",
    "find_tables",
    "markdown_tables",
]

#: Допуск совпадения границ вертикальной линии с полосой заголовка, в пунктах.
_RULE_EPS = 1.0

#: Компактная форма якоря заголовка таблицы: слово «наименование».
_NAME_PREFIX = "наимен"

#: Компактная форма заголовка количества: «кол», «количество».
_QTY_PREFIX = "кол"

#: Запас полосы заголовка по вертикали, когда линий сверху и снизу нет, в пунктах.
_BAND_PAD = 12.0


#: Максимальный зазор между словами одной ячейки, в пунктах.
_CELL_GAP = 8.0

#: Запас слева от первой ячейки заголовка без вертикальных линий, в пунктах.
_AREA_LEFT_PAD = 40.0

#: Запас справа от последней ячейки заголовка без вертикальных линий, в пунктах.
_AREA_RIGHT_PAD = 150.0

#: Минимальное число вертикальных линий для колонок по линиям.
_MIN_V_RULES = 3

#: Разрыв между соседними строками текста, после которого таблица заканчивается.
_ROW_GAP = 40.0

#: Минимальная высота заголовка, в пунктах.
_MIN_HEADER_HEIGHT = 4.0

#: Минимальная ширина колонки, в пунктах.
_MIN_COLUMN_WIDTH = 4.0

# Двойная граница графы: вертикальные линии ближе этого расстояния (pt) — одна граница.
# Рамки граф часто рисуют двумя линиями с зазором 3–6 pt; между ними ложных столбцов нет.
_DOUBLE_RULE_GAP = 8.0

# Допуск, с которым горизонтальная линия «проходит над словом» по x (pt).
_COVER_EPS = 1.0

# Допуск по y, с которым линия считается линией верха полосы заголовка (pt).
_TOP_RULE_EPS = 2.0

#: Минимальное число ячеек заголовка.
_MIN_CELLS = 2

#: Минимальное число распознанных ролей.
_MIN_ROLES = 2

#: Компактная форма слова «тип»: отдельная роль без префикса.
_TYPE_WORD = "тип"

#: Компактная форма заголовка позиции: «поз», «позиция».
_POS_PREFIX = "поз"

#: Компактная форма заголовка массы: «масса».
_MASS_PREFIX = "масс"

#: Компактная форма заголовка примечания: «примечание».
_NOTE_PREFIX = "примечан"

#: Компактные формы заголовков поставщика: «поставщик», «изготовитель», «завод».
_SUPPLIER_PREFIXES = ("поставщ", "изготовит", "завод")

#: Компактная форма заголовка кода: «код».
_CODE_PREFIX = "код"

#: Компактная форма заголовка единицы: «ед», «ед. изм.», «единица измерения».
_UNIT_PREFIX = "ед"

#: Максимальная длина компактной формы, которая считается ролью «unit» по префиксу «ед».
_UNIT_PREFIX_MAX_LEN = 8

#: Компактная форма заголовка единицы измерения: «единица измерения».
_UNIT_WORD = "единиц"

#: Компактные формы, по которым ячейка относится к обозначению или марке.
_MARK_WORDS = ("обозначен", "марк")

#: Компактная форма заголовка обозначения: «обозначение».
_MARK_PREFIX = "обозначен"

#: Порядок ролей: первое совпадение выигрывает, роли «кол» и «единиц» не пересекаются.
_ROLE_ORDER: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (
    ("name", (_NAME_PREFIX,), ()),
    ("qty", (_QTY_PREFIX,), ()),
    ("unit", (), (_UNIT_WORD,)),
    ("mark", (), (_MARK_WORDS[0], _MARK_WORDS[1])),
    ("pos", (_POS_PREFIX,), ()),
    ("mass", (_MASS_PREFIX,), ()),
    ("note", (_NOTE_PREFIX,), ()),
    ("supplier", _SUPPLIER_PREFIXES, ()),
    ("code", (_CODE_PREFIX,), ()),
)

#: Графа массы: «Масса ед., кг», «Масса единицы, кг», «Вес, кг», «Ед. вес», «Ед., кг».
#: Проверяется раньше остальных: слова «единица» и «ед.» в ней — не единица измерения.
_MASS_HEADER_RE = re.compile(r"(?:ед[а-я]*[.,]*)?(?:масс|вес)|ед[а-я]*[.,]*кг")

#: Символ переноса, снимаемый при склейке ячеек заголовка.
_HYPHEN = "-"

#: Минимальная доля длины горизонтальной линии в ширине таблицы, чтобы линия
#: считалась границей строки.
_MIN_RULE_WIDTH_SHARE = 0.5

#: Допуск совпадения координат слов при разборе строк без вертикальных линий.
_ROW_LINE_TOL = 4.0

#: Высота полосы подписи над заголовком таблицы, в пунктах.
_CAPTION_BAND = 60.0

#: Высота полосы, где ищется название «Спецификация …», если рядом с таблицей текста нет.
_FAR_CAPTION_BAND = 150.0

#: Название перечня: только его можно отнести к таблице на расстоянии.
_FAR_CAPTION_RE = re.compile(r"спецификаци|ведомост")

#: Боковые поля рамки листа: «Подп. и дата», «Взам. инв. №», «Согласовано».
_SIDE_FIELD_RE = re.compile(r"подп|взам|инв\.?\s*№|согласован")

#: Минимальная высота строки в пунктах: полосы тоньше отбрасываются.
_MIN_ROW_HEIGHT = 2.0

#: Запас по x от слов заголовка до подписи: слова заголовка в подпись не берутся.
_CAPTION_X_PAD = 20.0

#: Компактная форма слова «количество» в заголовке соседней таблицы.
_QTY_ANCHOR = "кол"

#: Символы, из которых состоит разделительная строка Markdown-таблицы.
_MD_SEPARATOR_CHARS = frozenset("-: ")

#: Номер листа для таблиц, разобранных из Markdown: у них нет разметки страницы.
_MD_PAGE = 0


@dataclass(slots=True)
class TableFrame:
    """Рамка таблицы: заголовок, колонки и область разбора.

    Attributes:
        page: Номер листа.
        header: Тексты ячеек заголовка слева направо.
        roles: Роль колонки по индексу колонки.
        columns: Границы колонок: пары ``(x0, x1)`` слева направо.
        area: Область таблицы: ``(x0, x1, top, bottom)``.
        header_bottom: Нижняя граница заголовка.
    """

    page: int
    header: list[str] = field(default_factory=list)
    roles: dict[str, int] = field(default_factory=dict)
    columns: list[tuple[float, float]] = field(default_factory=list)
    area: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    header_bottom: float = 0.0


class RawTable(BaseModel):
    """Сырая таблица листа: заголовок, роли и строки ячеек.

    Attributes:
        page: Номер листа.
        header: Тексты ячеек заголовка слева направо.
        roles: Роль колонки: индекс колонки в :attr:`header`.
        caption: Название таблицы или ``''``.
        rows: Строки таблицы: ячейки слева направо.
        row_gaps: Разрывы между соседними строками в пунктах.
        ruled: True, когда колонки заданы вертикальными линиями.
        mixed_qty: Индексы строк, где в ячейке количества несколько чисел и
            разделить строку на позиции не удалось.
        sheet_code: Шифр листа, на котором стоит таблица, или ``''``.
        sheet_title: Название листа или ``''``.
    """

    page: int
    header: list[str] = Field(default_factory=list)
    roles: dict[str, int] = Field(default_factory=dict)
    caption: str = ""
    rows: list[list[str]] = Field(default_factory=list)
    row_gaps: list[float] = Field(default_factory=list)
    ruled: bool = False
    mixed_qty: list[int] = Field(default_factory=list)
    sheet_code: str = ""
    sheet_title: str = ""


def _role_of(value: str) -> str | None:
    """Роль ячейки заголовка по её компактной форме или ``None``.

    Args:
        value: Компактная форма текста ячейки.

    Returns:
        Название роли по :data:`_ROLE_ORDER` или ``None``, если ролей нет.
    """
    if not value:
        return None
    if _MASS_HEADER_RE.match(value):
        return "mass"
    # Роль «unit» по префиксу «ед» только у коротких форм: «Ед. изм.», но не
    # «Единственный параметр изделия».
    if value.startswith(_UNIT_PREFIX) and len(value) <= _UNIT_PREFIX_MAX_LEN:
        return "unit"
    # Роль «mark» по слову «тип» только когда ячейка состоит из одного слова.
    if value == _TYPE_WORD:
        return "mark"
    for role, prefixes, words in _ROLE_ORDER:
        if any(value.startswith(prefix) for prefix in prefixes):
            return role
        if any(word in value for word in words):
            return role
    return None


def detect_roles(header_cells: list[str]) -> dict[str, int]:
    """Роли колонок по ячейкам заголовка: роль занимает левую из свободных колонок.

    Функция не читает файлы и не знает про разметку страницы, поэтому её можно
    применять и к заголовкам таблиц, разобранным из Markdown.

    Args:
        header_cells: Тексты ячеек заголовка слева направо.

    Returns:
        Словарь ``роль -> индекс колонки``; повтор роли не перезаписывает первую
        колонку.
    """
    roles: dict[str, int] = {}
    for index, cell in enumerate(header_cells):
        role = _role_of(compact(cell))
        if role is None or role in roles:
            continue
        roles[role] = index
    return roles


def _roles_of(cells: list[str]) -> dict[str, int]:
    """Роли колонок заголовка таблицы листа: см. :func:`detect_roles`."""
    return detect_roles(cells)


def _covers(rule: Rule, word: Word) -> bool:
    """True, когда горизонтальная линия проходит над/под словом по всей его ширине."""
    return rule.x0 <= word.x0 + _COVER_EPS and rule.x1 >= word.x1 - _COVER_EPS


def _h_rules_around(layout: PageLayout, anchor: Word) -> tuple[float, float] | None:
    """Ближайшие горизонтальные линии сверху и снизу слова-якоря.

    Берутся только линии, проходящие над/под самим якорем по всей его ширине:
    короткий отрезок соседней графы или линия другой таблицы на той же высоте
    шапку не обрезают.

    Args:
        layout: Разметка листа.
        anchor: Слово заголовка «наименование».

    Returns:
        Пара ``(top, bottom)`` полос заголовка или ``None``, если одной из линий нет.
    """
    above = [rule for rule in layout.h_rules if rule.top < anchor.top and _covers(rule, anchor)]
    below = [
        rule for rule in layout.h_rules if rule.bottom > anchor.bottom and _covers(rule, anchor)
    ]
    if not above or not below:
        return None
    return max(rule.top for rule in above), min(rule.bottom for rule in below)


def _band_of(layout: PageLayout, anchor: Word) -> tuple[float, float]:
    """Полоса заголовка вокруг слова-якоря по вертикали.

    Args:
        layout: Разметка листа.
        anchor: Слово заголовка «наименование».

    Returns:
        Пара ``(top, bottom)``: границы полосы заголовка.
    """
    rules = _h_rules_around(layout, anchor)
    if rules is not None:
        return rules
    return anchor.top - _BAND_PAD, anchor.bottom + _BAND_PAD


def _v_rules_crossing(layout: PageLayout, band: tuple[float, float]) -> list[Rule]:
    """Вертикальные линии, пересекающие полосу заголовка.

    Линия подходит, если она хотя бы пересекает полосу заголовка: линия, которая
    начинается внутри заголовка, тоже задаёт колонку. Горизонтальные отрезки
    (``x0`` равно ``x1`` с точностью до :data:`_RULE_EPS`) отбрасываются.

    Args:
        layout: Разметка листа.
        band: Границы полосы заголовка ``(top, bottom)``.

    Returns:
        Вертикальные линии, пересекающие полосу заголовка.
    """
    top, bottom = band
    return [
        rule
        for rule in layout.v_rules
        if abs(rule.x0 - rule.x1) <= _RULE_EPS
        and rule.top <= bottom + _RULE_EPS
        and rule.bottom >= top - _RULE_EPS
    ]


def _band_words_of(layout: PageLayout, band: tuple[float, float], turned: bool = True) -> list[Word]:
    """Слова, целиком лежащие в полосе заголовка ``(top, bottom)``.

    Args:
        layout: Разметка листа.
        band: Границы полосы заголовка.
        turned: Брать ли вертикальные надписи: ими подписывают узкие графы.
    """
    top, bottom = band
    words = layout.words
    if turned:
        words = words + [
            word for word in layout.rotated_words if not _SIDE_FIELD_RE.search(word.text.lower())
        ]
    return [
        word
        for word in words
        if word.top >= top - _RULE_EPS and word.bottom <= bottom + _RULE_EPS
    ]


def _table_extent(
    layout: PageLayout, anchor: Word, band: tuple[float, float]
) -> tuple[float, float] | None:
    """Ширина таблицы по линии верха шапки: ``(x0, x1)`` или ``None``.

    Самая длинная из горизонтальных линий у верха полосы заголовка (с точностью
    :data:`_TOP_RULE_EPS`), проходящих над якорем. Её концы — края таблицы: так
    вертикальные линии чертежа за пределами таблицы (надписи, масштаб) не
    расширяют её.
    """
    top = band[0]
    candidates = [
        rule
        for rule in layout.h_rules
        if abs(rule.top - top) <= _TOP_RULE_EPS and _covers(rule, anchor)
    ]
    if not candidates:
        return None
    widest = max(candidates, key=lambda rule: rule.x1 - rule.x0)
    # Общая линия над несколькими таблицами (рядом стоящие таблицы под одной рамкой)
    # ширину одной таблицы не задаёт: тогда колонки набираются по ячейкам.
    for other in layout.words:
        if other is anchor or not compact(other.text).startswith(_NAME_PREFIX):
            continue
        if band[0] <= other.top and other.bottom <= band[1] and widest.x0 <= other.x0 <= widest.x1:
            return None
    return widest.x0, widest.x1


def _merge_double_rules(rules: list[Rule]) -> list[Rule]:
    """Склеить вертикальные линии ближе :data:`_DOUBLE_RULE_GAP` в одну границу.

    Склеенная линия: ``x`` — среднее, ``top`` — минимум, ``bottom`` — максимум.
    """
    groups: list[list[Rule]] = []
    for rule in sorted(rules, key=lambda rule: rule.x0):
        if groups and rule.x0 - groups[-1][-1].x0 < _DOUBLE_RULE_GAP:
            groups[-1].append(rule)
        else:
            groups.append([rule])
    merged: list[Rule] = []
    for group in groups:
        if len(group) == 1:
            merged.append(group[0])
            continue
        x = sum(rule.x0 for rule in group) / len(group)
        merged.append(
            Rule(
                x0=x,
                x1=x,
                top=min(rule.top for rule in group),
                bottom=max(rule.bottom for rule in group),
            )
        )
    return merged


def _group_rules(
    layout: PageLayout, anchor: Word, band: tuple[float, float], v_rules: list[Rule]
) -> list[Rule]:
    """Линии таблицы слова-якоря; двойные линии склеены (:func:`_merge_double_rules`).

    Если у верха шапки есть горизонтальная линия над якорем (:func:`_table_extent`),
    берутся все вертикальные линии полосы в её пределах. Иначе — набор по ячейкам
    (:func:`_group_by_cells`).
    """
    extent = _table_extent(layout, anchor, band)
    if extent is not None:
        x0, x1 = extent
        inside = [
            rule for rule in v_rules if x0 - _COVER_EPS <= rule.x0 <= x1 + _COVER_EPS
        ]
        if inside:
            return _merge_double_rules(inside)
    return _merge_double_rules(_group_by_cells(layout, anchor, band, v_rules))


def _group_by_cells(
    layout: PageLayout, anchor: Word, band: tuple[float, float], v_rules: list[Rule]
) -> list[Rule]:
    """Линии, принадлежащие таблице слова-якоря.

    От ближайших к якорю линий слева и справа набор расширяется линиями, которые
    делят ячейки заголовка: линия включается, если в промежуток между ней и уже
    включённой линией попадает слово заголовка. Линии, за которыми слов нет,
    отбрасываются, поэтому соседние таблицы со своими линиями не смешиваются.

    Args:
        layout: Разметка листа.
        anchor: Слово заголовка «наименование».
        band: Границы полосы заголовка ``(top, bottom)``.
        v_rules: Вертикальные линии, пересекающие полосу заголовка.

    Returns:
        Линии группы якоря слева направо.
    """
    if not v_rules:
        return []

    ordered = sorted(v_rules, key=lambda rule: rule.x0)
    left = max((rule for rule in ordered if rule.x0 <= anchor.x0), key=lambda rule: rule.x0)
    right = min((rule for rule in ordered if rule.x0 >= anchor.x1), key=lambda rule: rule.x0)
    group = [left, right] if left is not right else [left]

    words = _band_words_of(layout, band)

    def _split(left_rule: Rule, right_rule: Rule) -> bool:
        """True, когда между линиями есть слово заголовка: линия делит ячейки."""
        return any(
            word.x0 > left_rule.x0 + _RULE_EPS and word.x1 < right_rule.x0 - _RULE_EPS
            for word in words
        )

    # Вправо: пока следующая линия делит ячейки, она принадлежит той же таблице.
    while True:
        candidates = [rule for rule in ordered if rule.x0 > group[-1].x0 + _RULE_EPS]
        if not candidates:
            break
        nearest = min(candidates, key=lambda rule: rule.x0)
        if not _split(group[-1], nearest):
            break
        group.append(nearest)

    # Влево: линия включается, если она делит ячейки с ближайшей включённой линией.
    while True:
        candidates = [rule for rule in ordered if rule.x0 < group[0].x0 - _RULE_EPS]
        if not candidates:
            break
        nearest = max(candidates, key=lambda rule: rule.x0)
        if not _split(nearest, group[0]):
            break
        group.insert(0, nearest)

    return group


def _rule_bounds(v_rules: list[Rule]) -> list[tuple[float, float]]:
    """Границы колонок по вертикальным линиям: промежутки между соседними линиями.

    Args:
        v_rules: Вертикальные линии, пересекающие полосу заголовка.

    Returns:
        Пары ``(x0, x1)`` — промежутки между соседними линиями слева направо.
    """
    keys = sorted({round(rule.x0, 2) for rule in v_rules})
    bounds: list[tuple[float, float]] = []
    for left, right in zip(keys, keys[1:], strict=False):
        if right - left > _MIN_COLUMN_WIDTH:
            bounds.append((left, right))
    return bounds


def _band_words(
    layout: PageLayout, anchor: Word, band: tuple[float, float], v_rules: list[Rule]
) -> list[Word]:
    """Слова полосы заголовка, относящиеся к таблице этого якоря.

    Слово попадает в заголовок, если оно лежит в полосе заголовка и, когда есть
    вертикальные линии, находится между крайними линиями таблицы; без линий — если
    ближайший к нему слева якорь «наименование» — этот (слова левее первого якоря
    относятся к первому).

    Args:
        layout: Разметка листа.
        anchor: Слово заголовка «наименование».
        band: Границы полосы заголовка ``(top, bottom)``.
        v_rules: Вертикальные линии, пересекающие полосу заголовка.

    Returns:
        Слова полосы заголовка слева направо.
    """
    # Без линий вертикальную надпись не отличить от размеров и подписей чертежа.
    words = _band_words_of(layout, band, turned=len(v_rules) >= _MIN_V_RULES)
    if v_rules:
        left = min(rule.x0 for rule in v_rules)
        right = max(rule.x1 for rule in v_rules)
        words = [
            word
            for word in words
            if word.x0 >= left - _RULE_EPS and word.x1 <= right + _RULE_EPS
        ]
        return sorted(words, key=lambda item: (item.top, item.x0))

    # Без линий слово шапки относится к ближайшему слева якорю «наименование»
    # той же полосы; слова левее первого якоря («Поз.», «Обозначение») — к первому.
    # Расстояние до якоря не ограничено: столбец наименования бывает очень широким.
    anchors = sorted(
        (word for word in words if compact(word.text).startswith(_NAME_PREFIX)),
        key=lambda item: item.x0,
    )
    if not any(item is anchor for item in anchors):
        anchors = sorted([*anchors, anchor], key=lambda item: item.x0)
    index = next(i for i, item in enumerate(anchors) if item is anchor)
    left = anchor.x0 if index > 0 else float("-inf")
    right = anchors[index + 1].x0 if index + 1 < len(anchors) else float("inf")
    picked = [word for word in words if left - _RULE_EPS <= word.x0 < right - _RULE_EPS]
    if not any(item is anchor for item in picked):
        picked.append(anchor)
    return sorted(picked, key=lambda item: (item.top, item.x0))


def _gap(left: Word, right: Word) -> float:
    """Разрыв по x между словами: 0, когда они перекрываются."""
    return max(0.0, max(left.x0, right.x0) - min(left.x1, right.x1))


def _cells_of(words: list[Word]) -> list[list[Word]]:
    """Склеить слова заголовка в ячейки по перекрытию и зазору по x.

    Слова разных строк, перекрывающиеся по x, относятся к одной ячейке, поэтому
    заголовок с переносом («Обозна-» / «чение») собирается в одну ячейку.

    Args:
        words: Слова заголовка.

    Returns:
        Ячейки: списки слов слева направо, внутри строки сверху вниз.
    """
    cells: list[list[Word]] = []
    for word in sorted(words, key=lambda item: (item.x0, item.top)):
        for cell in cells:
            # Слово относится к ячейке, если близко к её последнему слову: так
            # «Ед.» и «изм.» с зазором в два пункта собираются в одну ячейку.
            if _gap(cell[-1], word) <= _CELL_GAP:
                cell.append(word)
                break
        else:
            cells.append([word])
    return cells


def _cell_text(words: list[Word]) -> str:
    """Текст ячейки заголовка: слова через пробел, перенос склеивается без пробела.

    Args:
        words: Слова ячейки.

    Returns:
        Текст ячейки.
    """
    pieces: list[str] = []
    for word in sorted(words, key=lambda item: (item.top, item.x0)):
        text = word.text.strip()
        if not text:
            continue
        if pieces and pieces[-1].endswith(_HYPHEN):
            pieces[-1] = pieces[-1][:-1] + text
        else:
            pieces.append(text)
    return " ".join(pieces)


def _cell_bounds(cells: list[list[Word]], left: float, right: float) -> list[tuple[float, float]]:
    """Границы ячеек заголовка по x: середина между соседними ячейками.

    Границы считаются по склеенным ячейкам, а не по отдельным словам: слова
    «Ед.» и «изм.» с зазором меньше :data:`_CELL_GAP` образуют одну ячейку и одну
    колонку. Крайние колонки открываются до границ области таблицы: последняя
    доходит до ``right``, иначе числа строк, стоящие правее последнего слова
    заголовка, не попали бы ни в одну колонку.

    Args:
        cells: Ячейки заголовка слева направо.
        left: Левая граница области таблицы.
        right: Правая граница области таблицы.

    Returns:
        Пары ``(x0, x1)``: границы колонок слева направо.
    """
    spans = [(min(word.x0 for word in cell), max(word.x1 for word in cell)) for cell in cells]
    bounds: list[tuple[float, float]] = []
    for index, (start_word, end_word) in enumerate(spans):
        start = left if index == 0 else (spans[index - 1][1] + start_word) / 2
        # Последняя колонка открыта до правого края области: строки правее последнего
        # слова заголовка всё равно относятся к этой колонке.
        end = right if index == len(spans) - 1 else (end_word + spans[index + 1][0]) / 2
        bounds.append((start, end))
    return bounds


def _column_of(bounds: list[tuple[float, float]], center: float) -> int | None:
    """Номер колонки, в которую попадает слово по центру ``(x0 + x1) / 2``.

    Args:
        bounds: Границы колонок слева направо.
        center: Центр слова по x.

    Returns:
        Номер колонки или ``None``, если центр вне колонок.
    """
    for index, (left, right) in enumerate(bounds):
        if left <= center <= right:
            return index
    return None


def _header_bottom(cells: list[list[Word]]) -> float:
    """Нижняя граница заголовка: самый низ слов заголовка."""
    return max(word.bottom for cell in cells for word in cell)


def _header_top(cells: list[list[Word]]) -> float:
    """Верхняя граница заголовка: самый верх слов заголовка."""
    return min(word.top for cell in cells for word in cell)


def _neighbour_x(
    layout: PageLayout, anchor: Word, header_bottom: float
) -> tuple[float, float]:
    """Границы соседних заголовков той же высоты по x.

    Соседом считается только другая таблица: её якорь «наименование» в той же
    полосе заголовка и слова, связанные с этим якорем (как в :func:`_band_words`).
    Слова заголовка самой таблицы (в том числе её «Кол.») соседями не считаются,
    иначе правая граница обрезалась бы по собственной колонке количества.

    Args:
        layout: Разметка листа.
        anchor: Слово заголовка «наименование» этой таблицы.
        header_bottom: Нижняя граница заголовка этой таблицы.

    Returns:
        Пара ``(left, right)``: левее и правее этой таблицы соседние заголовки;
        ``(0.0, 0.0)`` когда соседей нет.
    """
    own = {id(word) for word in _band_words(layout, anchor, _band_of(layout, anchor), [])}
    left = 0.0
    right = 0.0
    for other in layout.words:
        if other is anchor or not compact(other.text).startswith(_NAME_PREFIX):
            continue
        if abs(other.top - anchor.top) > _BAND_PAD:
            continue
        if abs(other.bottom - header_bottom) > _BAND_PAD:
            continue
        chain = [
            word
            for word in _band_words(layout, other, _band_of(layout, other), [])
            if id(word) not in own
        ] or [other]
        if other.x0 >= anchor.x1:
            edge = min(word.x0 for word in chain)
            right = edge if right == 0.0 else min(right, edge)
        elif other.x1 <= anchor.x0:
            edge = max(word.x1 for word in chain)
            left = edge if left == 0.0 else max(left, edge)
    return left, right


def _area_x(
    cells: list[list[Word]],
    v_rules: list[Rule],
    headers: list[TableFrame],
    header_bottom: float,
    layout: PageLayout,
    anchor: Word,
) -> tuple[float, float]:
    """Границы области таблицы по x.

    С вертикальными линиями область равна промежутку между крайними линиями; без
    них — от первой ячейки заголовка с запасом :data:`_AREA_LEFT_PAD` до последней
    ячейки с запасом :data:`_AREA_RIGHT_PAD`, но не дальше соседнего заголовка той
    же высоты: соседями служат и уже готовые рамки :attr:`headers`, и слова
    «наименование»/«кол» соседних таблиц из :func:`_neighbour_x`.

    Args:
        cells: Ячейки заголовка слева направо.
        v_rules: Вертикальные линии, пересекающие полосу заголовка.
        headers: Рамки всех заголовков листа.
        header_bottom: Нижняя граница заголовка этой таблицы.
        layout: Разметка листа.
        anchor: Слово заголовка «наименование» этой таблицы.

    Returns:
        Пара ``(x0, x1)``.
    """
    if v_rules:
        return min(rule.x0 for rule in v_rules), max(rule.x1 for rule in v_rules)

    left = min(word.x0 for word in cells[0]) - _AREA_LEFT_PAD
    right = max(word.x1 for word in cells[-1]) + _AREA_RIGHT_PAD
    for other in headers:
        # Обрезаем только соседний заголовок той же высоты: таблицы рядом не смешиваются.
        if abs(other.header_bottom - header_bottom) > _BAND_PAD:
            continue
        if other.area[0] >= left:
            right = min(right, other.area[0])
        elif other.area[1] <= right:
            left = max(left, other.area[1])
    # Слова соседних заголовков ограничивают область и до появления их рамок.
    neighbour_left, neighbour_right = _neighbour_x(layout, anchor, header_bottom)
    if neighbour_right:
        right = min(right, neighbour_right)
    if neighbour_left:
        left = max(left, neighbour_left)
    return left, right


def _area_bottom(
    layout: PageLayout,
    header_bottom: float,
    v_rules: list[Rule],
    headers: list[TableFrame],
    x0: float,
    x1: float,
) -> float:
    """Нижняя граница области таблицы по y.

    С вертикальными линиями область доходит до самого низа этих линий; без них — до
    разрыва между соседними строками текста больше :data:`_ROW_GAP`. В любом случае
    область не опускается ниже ``stamp_top`` и ниже следующего заголовка в той же
    полосе по x.

    Args:
        layout: Разметка листа.
        header_bottom: Нижняя граница заголовка.
        v_rules: Вертикальные линии, пересекающие полосу заголовка.
        headers: Рамки всех заголовков листа.
        x0: Левая граница области.
        x1: Правая граница области.

    Returns:
        Нижняя граница области в пунктах.
    """
    bottom = header_bottom
    if v_rules:
        bottom = max(bottom, max(rule.bottom for rule in v_rules))
    else:
        bottom = _text_bottom(layout, header_bottom, x0, x1)

    # По штампу обрезаем, только если он пересекает таблицу по горизонтали: таблица
    # левее штампа может спускаться ниже его верха.
    stamp_left = min((word.x0 for word in layout.stamp_words), default=None)
    stamp_overlaps = stamp_left is None or stamp_left < x1
    if layout.stamp_top is not None and layout.stamp_top > header_bottom and stamp_overlaps:
        bottom = min(bottom, layout.stamp_top)

    for other in headers:
        if not other.columns:
            continue
        if other.header_bottom <= header_bottom:
            continue
        if other.columns[-1][0] >= x1 or other.columns[0][1] <= x0:
            continue
        bottom = min(bottom, other.header_bottom)
    return bottom


def _text_bottom(layout: PageLayout, header_bottom: float, x0: float, x1: float) -> float:
    """Низ текста таблицы: строки до разрыва больше :data:`_ROW_GAP`.

    Args:
        layout: Разметка листа.
        header_bottom: Нижняя граница заголовка.
        x0: Левая граница области.
        x1: Правая граница области.

    Returns:
        Нижняя граница области по тексту.
    """
    lines = [
        line
        for line in group_lines(
            [
                word
                for word in layout.words
                if word.top > header_bottom + _RULE_EPS
                and word.x1 > x0
                and word.x0 < x1
            ]
        )
    ]
    if not lines:
        return header_bottom

    # Область идёт до последней строки, пока разрыв до следующей строки не больше
    # _ROW_GAP: пустые строки таблицы не обрывают её раньше штампа.
    bottom = max(word.bottom for word in lines[0])
    for line in lines[1:]:
        if min(word.top for word in line) - bottom > _ROW_GAP:
            break
        bottom = max(word.bottom for word in line)
    return bottom


def _frame_of(
    layout: PageLayout, anchor: Word, headers: list[TableFrame]
) -> TableFrame | None:
    """Рамка таблицы для слова-якоря заголовка или ``None``.

    Args:
        layout: Разметка листа.
        anchor: Слово заголовка «наименование».
        headers: Рамки всех заголовков листа; нужны для ограничения области.

    Returns:
        Рамка таблицы или ``None``, когда заголовок или колонки не найдены.
    """
    band = _band_of(layout, anchor)
    v_rules = _group_rules(layout, anchor, band, _v_rules_crossing(layout, band))
    words = _band_words(layout, anchor, band, v_rules)

    cells = _cells_of(words)
    if len(cells) < _MIN_CELLS:
        return None

    header_bottom = _header_bottom(cells)
    x0, x1 = _area_x(cells, v_rules, headers, header_bottom, layout, anchor)
    if x1 <= x0:
        return None

    if len(v_rules) >= _MIN_V_RULES:
        # Колонки заданы линиями: текст колонки — слова, центр которых в промежутке.
        bounds = _rule_bounds(v_rules)
        if len(bounds) < _MIN_CELLS:
            return None
        header = [
            _cell_text(
                [
                    word
                    for word in words
                    if x0 <= (word.x0 + word.x1) / 2 <= x1
                    and _column_of(bounds, (word.x0 + word.x1) / 2) == index
                ]
            )
            for index in range(len(bounds))
        ]
    else:
        # Колонки по склеенным ячейкам: крайние колонки открыты до границ области.
        bounds = _cell_bounds(cells, x0, x1)
        header = [_cell_text(cell) for cell in cells]

    # Пустые графы шапки выбрасываются вместе со своими границами: иначе номера ролей
    # указывали бы на соседние столбцы.
    keep = [index for index, text in enumerate(header) if text]
    header = [header[index] for index in keep]
    bounds = [bounds[index] for index in keep]
    if len(header) < _MIN_CELLS:
        return None

    roles = _roles_of(header)
    if len(roles) < _MIN_ROLES:
        return None

    bottom = _area_bottom(layout, header_bottom, v_rules, headers, x0, x1)

    return TableFrame(
        page=layout.number,
        header=header,
        roles=roles,
        columns=bounds,
        area=(x0, x1, _header_top(cells), bottom),
        header_bottom=header_bottom,
    )


def detect_frames(layout: PageLayout) -> list[TableFrame]:
    """Найти рамки таблиц на листе.

    Якорем таблицы служит слово, компактная форма которого начинается с
    «наимен», а в полосе заголовка обязательно есть слово на «кол». Полоса
    заголовка берётся между ближайшими горизонтальными линиями сверху и снизу
    якоря, а без них — от ``top - 12`` до ``bottom + 12``. Таблиц на листе может
    быть несколько: каждая обрабатывается независимо, и слова другой таблицы в
    полосу заголовка не попадают.

    Args:
        layout: Разметка листа.

    Returns:
        Рамки таблиц сверху вниз; лист без заголовка даёт пустой список.
    """
    anchors = [
        word
        for word in layout.words
        if compact(word.text).startswith(_NAME_PREFIX)
    ]
    anchors.sort(key=lambda item: (item.top, item.x0))

    headers: list[TableFrame] = []
    for anchor in anchors:
        band = _band_of(layout, anchor)
        v_rules = _group_rules(layout, anchor, band, _v_rules_crossing(layout, band))
        words = _band_words(layout, anchor, band, v_rules)
        if not any(compact(word.text).startswith(_QTY_PREFIX) for word in words):
            continue
        frame = _frame_of(layout, anchor, headers)
        if frame is None:
            continue
        if any(
            abs(other.header_bottom - frame.header_bottom) <= _MIN_HEADER_HEIGHT
            and other.columns[0][0] < frame.columns[-1][1]
            and other.columns[-1][1] > frame.columns[0][0]
            for other in headers
        ):
            continue
        # Якорь «Наименование» соседней таблицы даёт ту же рамку: дубли отбрасываются.
        if any(
            other.header == frame.header
            and other.columns == frame.columns
            and abs(other.header_bottom - frame.header_bottom) <= _MIN_HEADER_HEIGHT
            for other in headers
        ):
            continue
        headers.append(frame)

    headers.sort(key=lambda item: (item.header_bottom, item.columns[0][0] if item.columns else 0.0))
    return headers


#: Пробел между цифрой и дробной частью («4х1 ,5»).
_SPLIT_DECIMAL_RE = re.compile(r"(\d) ([.,]\d)")


def _is_lower(char: str) -> bool:
    """True, когда символ строчный: перенос склеивается только со строчной буквой."""
    return char.islower()


def _join_lines(lines: list[str]) -> str:
    """Склеить строки ячейки: перенос с дефисом и строчным продолжением без дефиса.

    Args:
        lines: Строки ячейки в порядке чтения.

    Returns:
        Текст ячейки: слова через пробел, перенос («кабель-» + «ный») склеенный
        в «кабельный».
    """
    pieces: list[str] = []
    for line in lines:
        text = line.strip()
        if not text:
            continue
        if pieces and pieces[-1].endswith(_HYPHEN) and _is_lower(text[0]):
            pieces[-1] = pieces[-1][:-1] + text
        else:
            pieces.append(text)
    return " ".join(pieces)


def _cell_text_of(words: list[Word]) -> str:
    """Текст ячейки: строки по перекрытию по высоте, в строке слова по ``x0``."""
    lines: list[str] = []
    for line in group_rows(words):
        lines.append(" ".join(word.text for word in line))
    # OCR режет «4х1,5» на «4х1» и «,5»: дробная часть приклеивается к числу.
    return _SPLIT_DECIMAL_RE.sub(r"\1\2", _join_lines(lines))


def _column_words(words: list[Word], bounds: list[tuple[float, float]]) -> list[list[Word]]:
    """Слова колонок: слово относится к колонке, в которую попадает его центр по x.

    Слова, центры которых вне колонок, отбрасываются.

    Args:
        words: Слова области таблицы.
        bounds: Границы колонок слева направо.

    Returns:
        Списки слов колонок той же длины, что и ``bounds``.
    """
    columns: list[list[Word]] = [[] for _ in bounds]
    for word in words:
        index = _column_of(bounds, (word.x0 + word.x1) / 2)
        if index is not None:
            columns[index].append(word)
    return columns


def _row_cells(words: list[Word], bounds: list[tuple[float, float]]) -> list[str]:
    """Ячейки строки: по одной на колонку, число ячеек равно числу колонок."""
    return [_cell_text_of(column) for column in _column_words(words, bounds)]


def _band_rows(
    words: list[Word], bounds: list[tuple[float, float]], roles: dict[str, int]
) -> tuple[list[list[str]], bool]:
    """Строки одной полосы таблицы: обычно одна, а при нескольких количествах — по позиции.

    Args:
        words: Слова полосы между двумя линиями.
        bounds: Границы колонок.
        roles: Роли колонок.

    Returns:
        Пара ``(строки ячеек, осталось ли несколько количеств в одной строке)``.
        Количества неразделённой строки соединены :data:`QTY_LINES_SEP`.
    """
    columns = _column_words(words, bounds)
    parts = split_columns(columns, roles)
    if parts is not None:
        return [[_cell_text_of(column) for column in part] for part in parts], False

    cells = [_cell_text_of(column) for column in columns]
    qty_index = roles.get("qty")
    if qty_index is None or not 0 <= qty_index < len(columns):
        return [cells], False
    lines = quantity_lines(columns[qty_index])
    if len(lines) < 2:
        return [cells], False
    cells[qty_index] = QTY_LINES_SEP.join(_cell_text_of(line) for line in lines)
    return [cells], True


def _row_rules(layout: PageLayout, frame: TableFrame) -> list[float]:
    """Границы строк таблицы: ``top`` горизонтальных линий внутри области.

    Берутся только линии, которые лежат в пределах x таблицы и длиннее половины
    её ширины: короткие отрезки и линии соседней таблицы строками не считаются.

    Args:
        layout: Разметка листа.
        frame: Рамка таблицы.

    Returns:
        Отсортированные ``top`` линий сверху вниз.
    """
    x0, x1, _, bottom = frame.area
    width = x1 - x0
    tops: list[float] = []
    for rule in layout.h_rules:
        if rule.x1 - rule.x0 < width * _MIN_RULE_WIDTH_SHARE:
            continue
        if rule.x0 > x0 + _RULE_EPS or rule.x1 < x1 - _RULE_EPS:
            continue
        if rule.top < frame.header_bottom - _RULE_EPS or rule.top > bottom + _RULE_EPS:
            continue
        tops.append(rule.top)
    return sorted(tops)


def _separate_items(
    layout: PageLayout, frame: TableFrame, words: list[Word], top: float, bottom: float
) -> list[list[str]]:
    """Разделить смешанную полосу только при подтверждении каждой позиции сеткой и полями."""
    roles = frame.roles
    if not {"pos", "name", "mark", "qty", "unit"} <= roles.keys():
        return []
    bounds = frame.columns
    left, right = bounds[0][0], bounds[-1][1]
    # После удаления штампа и обработки графики граница может состоять
    # из нескольких отрезков. Через незакрытую графу линию не продлеваем.
    rules = sorted(
        (r for r in layout.h_rules if top + _RULE_EPS < r.top < bottom - _RULE_EPS),
        key=lambda r: r.x0,
    )
    cuts = []
    for rule in rules:
        if abs(rule.x0 - left) > _RULE_EPS:
            continue
        end = rule.x1
        for part in rules:
            if part.x0 > end + _RULE_EPS:
                break
            if abs(part.top - rule.top) <= _RULE_EPS:
                end = max(end, part.x1)
        if end >= right - _RULE_EPS:
            cuts.append(rule.top)
    if not cuts:
        return []

    levels = quantity_lines(_column_words(words, bounds)[roles["qty"]])
    rows = []
    numbers: set[str] = set()
    edges = [top - _RULE_EPS, *sorted(cuts), bottom + _RULE_EPS]
    for a, b in zip(edges, edges[1:]):
        part_words = [w for w in words if a <= (w.top + w.bottom) / 2 < b]
        if not part_words:
            return []
        row = _row_cells(part_words, bounds)
        if not has_quantity(row[roles["qty"]]):
            # Заголовок группы занимает всю ширину без внутренних вертикальных линий.
            if any(
                left + _RULE_EPS < r.x0 < right - _RULE_EPS and r.top < (a + b) / 2 < r.bottom
                for r in layout.v_rules
            ):
                return []
            row = [""] * len(bounds)
            row[roles["name"]] = _cell_text_of(part_words)
        else:
            number = row[roles["pos"]].removesuffix(".")
            if not re.fullmatch(r"\d+(?:\.\d+)*", number) or number in numbers:
                return []
            if not all(row[roles[key]] for key in ("name", "mark", "unit")):
                return []
            numbers.add(number)
        rows.append(row)
    return rows if len(numbers) == len(levels) else []


def _ruled_rows(
    layout: PageLayout, frame: TableFrame, bounds: list[tuple[float, float]], recover: bool
) -> tuple[list[list[str]], list[float], list[int]]:
    """Строки таблицы на линиях: строка — полоса между соседними линиями.

    Полосы выше первой строки под заголовком (сам заголовок) пропускаются, пустые
    полосы тоже. ``row_gaps`` — расстояние от ``bottom`` предыдущей строки до
    ``top`` следующей; для первой строки — от ``header_bottom``. Полоса с
    несколькими количествами делится на позиции (:func:`_band_rows`).

    Args:
        layout: Разметка листа.
        frame: Рамка таблицы.
        bounds: Границы колонок.
        recover: Проверять составные границы смешанных строк при извлечении позиций.

    Returns:
        Тройка ``(строки ячеек, разрывы между строками, строки с несколькими количествами)``.
    """
    tops = [top for top in _row_rules(layout, frame) if top > frame.header_bottom + _RULE_EPS]
    if len(tops) < 2:
        return [], [], []

    x0, x1, _, _ = frame.area
    rows: list[list[str]] = []
    gaps: list[float] = []
    mixed: list[int] = []
    previous = frame.header_bottom
    for top, next_top in zip(tops, tops[1:], strict=False):
        # Полоса ниже заголовка и слишком тонкие полосы строками не считаются.
        if next_top - top <= _MIN_ROW_HEIGHT:
            continue
        words = [
            word
            for word in layout.words
            if word.x0 >= x0 - _RULE_EPS
            and word.x1 <= x1 + _RULE_EPS
            and top - _RULE_EPS <= (word.top + word.bottom) / 2 <= next_top + _RULE_EPS
        ]
        if not words:
            continue
        band, is_mixed = _band_rows(words, bounds, frame.roles)
        if is_mixed and recover:
            parts = _separate_items(layout, frame, words, top, next_top)
            if parts:
                band, is_mixed = parts, False
        if is_mixed:
            mixed.append(len(rows))
        rows.extend(band)
        # Разрыв отсчитывается от предыдущей строки, поэтому он всегда больше нуля.
        # Позиции одной полосы идут вплотную.
        gaps.extend([max(0.0, top - previous), *[0.0] * (len(band) - 1)])
        previous = next_top
    return rows, gaps, mixed


def _line_rows(
    layout: PageLayout, frame: TableFrame, bounds: list[tuple[float, float]]
) -> tuple[list[list[str]], list[float], list[int]]:
    """Строки таблицы без линий: строка — слова, перекрывающиеся по высоте.

    В строку берутся слова, центр которых лежит внутри области таблицы, поэтому
    слова соседней таблицы рядом не попадают в строки этой. Строка-продолжение
    (дефис в конце ячейки колонки и строчная буква в начале) доклеивается к
    предыдущей строке, а не даёт строку новой.

    ``row_gaps`` — ``top`` строки минус ``bottom`` предыдущей строки; для первой
    строки — ``top`` минус ``header_bottom``.

    Args:
        layout: Разметка листа.
        frame: Рамка таблицы.
        bounds: Границы колонок.

    Returns:
        Тройка ``(строки ячеек, разрывы между строками, строки с несколькими количествами)``.
    """
    x0, x1, _, bottom = frame.area
    words = [
        word
        for word in layout.words
        if word.top > frame.header_bottom + _RULE_EPS
        and word.bottom <= bottom + _RULE_EPS
        and x0 <= (word.x0 + word.x1) / 2 <= x1
    ]
    rows: list[list[str]] = []
    gaps: list[float] = []
    mixed: list[int] = []
    previous = frame.header_bottom
    for line in group_rows(words):
        # Разрыв больше _ROW_GAP означает конец таблицы: строки ниже — уже другой текст.
        if rows and min(word.top for word in line) - previous > _ROW_GAP:
            break
        # Колонки уже заданы границами, поэтому слова раскладываются по ним целиком:
        # цепочка по x только теряла бы слова с большим зазором между колонками.
        cells = _row_cells(line, bounds)
        if rows and _is_continuation(rows[-1], cells):
            if _both_quantities(rows[-1], cells, frame.roles) and len(rows) - 1 not in mixed:
                mixed.append(len(rows) - 1)
            rows[-1] = _glue_cells(rows[-1], cells, frame.roles)
            continue
        rows.append(cells)
        gaps.append(max(0.0, min(word.top for word in line) - previous))
        previous = max(word.bottom for word in line)
    return rows, gaps, mixed


def _is_continuation(row: list[str], cells: list[str]) -> bool:
    """True, когда строка ``cells`` — продолжение строки ``row``.

    Продолжением считается строка, в которой хотя бы в одной колонке ячейка
    предыдущей строки заканчивается дефисом, а ячейка этой строки начинается со
    строчной буквы: это перенос одного слова («кабель-» / «ный»).

    Args:
        row: Ячейки предыдущей строки.
        cells: Ячейки текущей строки.

    Returns:
        True для строки-продолжения.
    """
    return any(
        left.endswith(_HYPHEN) and right[:1] and _is_lower(right[:1])
        for left, right in zip(row, cells, strict=False)
    )


def _both_quantities(row: list[str], cells: list[str], roles: dict[str, int]) -> bool:
    """True, когда своё количество есть и в строке, и в её продолжении."""
    index = roles.get("qty")
    if index is None or index >= len(row) or index >= len(cells):
        return False
    return has_quantity(row[index].split(QTY_LINES_SEP)[-1]) and has_quantity(cells[index])


def _glue_cells(
    row: list[str], cells: list[str], roles: dict[str, int] | None = None
) -> list[str]:
    """Склеить ячейки строки-продолжения в ячейки предыдущей строки.

    В колонке с переносом дефис снимается и текст доклеивается без пробела, в
    остальных колонках текст доклеивается через пробел. Два количества не
    сливаются в одно число, а соединяются :data:`QTY_LINES_SEP`.

    Args:
        row: Ячейки предыдущей строки.
        cells: Ячейки строки-продолжения.
        roles: Роли колонок; нужны только для колонки количества.

    Returns:
        Ячейки склеенной строки.
    """
    glued = list(row)
    qty_index = (roles or {}).get("qty") if _both_quantities(row, cells, roles or {}) else None
    for index, cell in enumerate(cells):
        if index >= len(glued):
            glued.append(cell)
            continue
        if index == qty_index:
            glued[index] = f"{glued[index]}{QTY_LINES_SEP}{cell}"
            continue
        if glued[index].endswith(_HYPHEN) and cell[:1] and _is_lower(cell[:1]):
            glued[index] = glued[index][:-1] + cell
        elif cell:
            glued[index] = f"{glued[index]} {cell}" if glued[index] else cell
    return glued


def _caption_of(layout: PageLayout, frame: TableFrame, headers: list[TableFrame]) -> str:
    """Подпись таблицы: слова в полосе :data:`_CAPTION_BAND` над заголовком.

    Если полоса пустая, берётся ближайшая строка выше, но только название перечня
    («Спецификация …», «Ведомость …») и не дальше :data:`_FAR_CAPTION_BAND`.

    Слова чужой таблицы (её область пересекается по x с этой) и слова самого
    заголовка в подпись не берутся.

    Args:
        layout: Разметка листа.
        frame: Рамка таблицы.
        headers: Рамки всех заголовков листа.

    Returns:
        Текст подписи в порядке чтения или ``''``.
    """
    x0, x1, header_top, _ = frame.area
    # Отсчёт от верхней линии шапки, если она есть прямо над словами шапки:
    # подпись стоит над рамкой таблицы, а не над текстом внутри ячейки.
    above = [
        rule.top
        for rule in layout.h_rules
        if header_top - _BAND_PAD <= rule.top <= header_top + _RULE_EPS
        and rule.x0 < x1
        and rule.x1 > x0
    ]
    reference = min(above) if above else header_top
    top = reference - _FAR_CAPTION_BAND
    words = [
        word
        for word in layout.words
        if word.bottom >= top - _RULE_EPS
        and word.bottom <= header_top + _RULE_EPS
        and word.x1 > x0 - _CAPTION_X_PAD
        and word.x0 < x1 + _CAPTION_X_PAD
    ]
    for other in headers:
        if other is frame:
            continue
        other_x0, other_x1, other_top, other_bottom = other.area
        if other_top >= header_top - _RULE_EPS:
            continue
        if other_x1 <= x0 - _CAPTION_X_PAD or other_x0 >= x1 + _CAPTION_X_PAD:
            continue
        words = [
            word
            for word in words
            if not (
                word.top >= other_top - _RULE_EPS
                and word.bottom <= other_bottom + _RULE_EPS
                and word.x1 > other_x0
                and word.x0 < other_x1
            )
        ]
    near = [word for word in words if word.bottom >= reference - _CAPTION_BAND - _RULE_EPS]
    lines = [
        " ".join(word.text for word in sorted(line, key=lambda item: item.x0))
        for line in group_lines(near or words, tol=_ROW_LINE_TOL)
    ]
    if near:
        return _join_lines(lines)
    return lines[-1] if lines and _FAR_CAPTION_RE.search(lines[-1].lower()) else ""


def _row_texts(
    layout: PageLayout, frame: TableFrame, bounds: list[tuple[float, float]], recover: bool
) -> tuple[list[list[str]], list[float], list[int]]:
    """Строки таблицы: по горизонтальным линиям, а без них — по строкам слов.

    Args:
        layout: Разметка листа.
        frame: Рамка таблицы.
        bounds: Границы колонок слева направо.
        recover: Проверять составные границы смешанных строк при извлечении позиций.

    Returns:
        Тройка ``(строки ячеек, разрывы, строки с несколькими количествами)``; длина ``row_gaps`` равна
        длине ``rows``.
    """
    ruled = _ruled_rows(layout, frame, bounds, recover)
    if ruled[0]:
        return ruled
    return _line_rows(layout, frame, bounds)


def _table_of(
    layout: PageLayout, frame: TableFrame, headers: list[TableFrame], recover: bool
) -> RawTable:
    """Сырая таблица по рамке: заголовок, роли, подпись, строки и разрывы.

    Колонки берутся из рамки: с вертикальными линиями это промежутки между линиями,
    без них — границы ячеек заголовка.

    Args:
        layout: Разметка листа.
        frame: Рамка таблицы.
        headers: Рамки всех заголовков листа.
        recover: Проверять составные границы смешанных строк при извлечении позиций.

    Returns:
        Сырая таблица листа.
    """
    bounds = frame.columns
    if frame.area[1] <= frame.area[0] or not bounds:
        return RawTable(
            page=layout.number,
            header=list(frame.header),
            roles=dict(frame.roles),
            caption=_caption_of(layout, frame, headers),
        )

    ruled = bool(_row_rules(layout, frame))
    rows, gaps, mixed = _row_texts(layout, frame, bounds, recover)

    return RawTable(
        page=layout.number,
        header=list(frame.header),
        roles=dict(frame.roles),
        caption=_caption_of(layout, frame, headers),
        rows=rows,
        row_gaps=gaps,
        ruled=ruled,
        mixed_qty=mixed,
        sheet_code=layout.sheet_code or "",
        sheet_title=layout.sheet_title or "",
    )


def _tables_on(layout: PageLayout, recover: bool) -> list[RawTable]:
    """Таблицы листа по рамкам :func:`detect_frames`."""
    # Порядок рамок уже задан: сверху вниз, при равной высоте — слева направо.
    headers = detect_frames(layout)
    return [_table_of(layout, frame, headers, recover) for frame in headers]


def _readable(tables: list[RawTable]) -> tuple[int, int]:
    """Сколько строк с названием и количеством прочитано и сколько граф узнано."""
    rows = 0
    for table in tables:
        name, qty = table.roles.get("name"), table.roles.get("qty")
        if name is None or qty is None:
            continue
        rows += sum(
            max(name, qty) < len(row)
            and any(char.isalpha() for char in row[name])
            and any(char.isdigit() for char in row[qty])
            for row in table.rows
        )
    return rows, sum(len(table.roles) for table in tables)


def find_tables(layout: PageLayout, *, recover: bool = False) -> list[RawTable]:
    """Разобрать таблицы листа: заголовок, роли, подпись и строки ячеек.

    Таблиц ищутся рамками :func:`detect_frames`; строки берутся по горизонтальным
    линиям, если в области есть линии длиннее половины ширины таблицы, иначе — по
    строкам слов. Колонки ячеек совпадают с колонками заголовка, поэтому длина
    каждой строки равна числу ячеек заголовка.

    Вертикальные надписи берутся в шапку, только если с ними лист читается не хуже:
    размер или марка чертежа рядом с шапкой не должны ломать обычную таблицу.

    Args:
        layout: Разметка листа.
        recover: Проверять составные границы смешанных строк при извлечении позиций.

    Returns:
        Сырые таблицы сверху вниз, при равной высоте — слева направо.
    """
    tables = _tables_on(layout, recover)
    if not layout.rotated_words:
        return tables
    plain = _tables_on(layout.model_copy(update={"rotated_words": []}), recover)
    rows, roles = _readable(tables)
    plain_rows, plain_roles = _readable(plain)
    return tables if rows >= plain_rows and roles >= plain_roles else plain


def _is_table_line(line: str) -> bool:
    """True, когда строка Markdown — строка таблицы: после отступов идёт ``|``."""
    return line.strip().startswith("|")


def _is_separator_line(line: str) -> bool:
    """True, когда строка — разделитель ``|---|:--:|``: ячейки из ``-``, ``:`` и пробелов."""
    body = line.strip().strip("|")
    if not body:
        return False
    return all(
        set(cell) <= _MD_SEPARATOR_CHARS and cell.strip()
        for cell in body.split("|")
    )


def _cells_of_line(line: str) -> list[str]:
    """Ячейки строки Markdown: строка без крайних ``|``, разбивка по ``|``, пробелы сняты."""
    body = line.strip().strip("|")
    return [cell.strip() for cell in body.split("|")]


def _fit_row(cells: list[str], width: int) -> list[str]:
    """Привести строку к числу колонок заголовка: нехватка добивается пустыми ячейками, лишнее отброшено."""
    if len(cells) < width:
        return cells + [""] * (width - len(cells))
    return cells[:width]


def _is_markdown_table(header: list[str]) -> bool:
    """True, когда в заголовке есть и ячейка на «наимен», и ячейка на «кол»."""
    values = [compact(cell) for cell in header]
    return any(value.startswith(_NAME_PREFIX) for value in values) and any(
        value.startswith(_QTY_PREFIX) for value in values
    )


def _caption_above(lines: list[str], start: int) -> str:
    """Ближайшая непустая строка не-таблицы выше строки ``start`` или ``''``."""
    for index in range(start - 1, -1, -1):
        line = lines[index].strip()
        if line and not _is_table_line(line):
            return line
    return ""


def _table_of_block(lines: list[str], start: int, end: int) -> RawTable | None:
    """Сырая таблица из блока строк ``lines[start:end]`` или ``None``, если это не таблица.

    Args:
        lines: Все строки текста.
        start: Номер первой строки блока (строка заголовка).
        end: Номер строки сразу после блока.

    Returns:
        Таблица с ``page=0``, ``ruled=True`` и подписью из строки над блоком.
    """
    header = _cells_of_line(lines[start])
    if len(header) < _MIN_CELLS or not _is_markdown_table(header):
        return None

    rows = [
        _fit_row(_cells_of_line(line), len(header))
        for line in lines[start + 1 : end]
        if not _is_separator_line(line)
    ]
    return RawTable(
        page=_MD_PAGE,
        header=header,
        roles=detect_roles(header),
        caption=_caption_above(lines, start),
        rows=rows,
        row_gaps=[],
        ruled=True,
    )


def markdown_tables(text: str) -> list[RawTable]:
    """Разобрать таблицы из текста Markdown, который возвращает OCR-движок.

    Таблица — блок подряд идущих строк, начинающихся (после отступов) с ``|``:
    первая строка блока — заголовок, остальные — данные. Строка-разделитель вида
    ``|---|:--:|`` пропускается. Блок без ячеек заголовка на «наимен» и на «кол»
    таблицей не считается и отбрасывается вместе со своими строками.

    Args:
        text: Текст с таблицами в разметке Markdown.

    Returns:
        Таблицы сверху вниз; текст между таблицами разрывает блок на две таблицы.
    """
    lines = text.splitlines()
    tables: list[RawTable] = []
    index = 0
    while index < len(lines):
        if not _is_table_line(lines[index]):
            index += 1
            continue
        end = index
        while end < len(lines) and _is_table_line(lines[end]):
            end += 1
        table = _table_of_block(lines, index, end)
        if table is not None:
            tables.append(table)
        index = end
    return tables
