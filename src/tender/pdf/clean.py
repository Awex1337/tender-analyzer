"""Чистка разметки листа: отсечение штампа, шифр и название листа.

Модуль работает только с координатами слов (``Word``) и не читает файлы: все
функции чистые, поэтому их удобно проверять синтетическими наборами слов.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from tender.pdf.layout import PageLayout, Rule, Word, fix_mojibake, group_lines
from tender.pdf.text_repair import repaired_words

if TYPE_CHECKING:  # pragma: no cover - только для подсказок типов
    import pdfplumber

__all__ = [
    "StampInfo",
    "compact",
    "layout_from_pdf_page",
    "page_needs_ocr",
    "layout_from_words",
    "merge_rules",
    "split_stamp",
    "stamp_keyword_count",
]

#: Категории ячеек заголовка штампа: префиксы и точные написания компактной формы.
#: «док» ищется только как точное совпадение, иначе «Документация» тоже подошла бы.
_STAMP_CATEGORIES: tuple[tuple[frozenset[str], frozenset[str]], ...] = (
    (frozenset({"изм"}), frozenset()),
    (frozenset({"колуч"}), frozenset()),
    (frozenset({"лист"}), frozenset()),
    (frozenset({"докум", "ндок", "nдок"}), frozenset({"док"})),
    (frozenset({"подп"}), frozenset()),
    (frozenset({"дата"}), frozenset()),
    (frozenset({"разраб"}), frozenset()),
    (frozenset({"провер"}), frozenset()),
    (frozenset({"нконтр"}), frozenset()),
    (frozenset({"гип"}), frozenset()),
    (frozenset({"утв"}), frozenset()),
)

#: Шифр листа: буквы, цифры и дефис, длина не меньше шести символов.
_SHEET_CODE_RE = re.compile(
    r"^(?=.*\d)(?=.*[A-ZА-ЯЁ])(?=.*-)"
    r"[0-9A-Za-zА-Яа-яЁё][0-9A-Za-zА-Яа-яЁё.\-/_]{5,}$"
)

#: Символы, обрезаемые по краям токена при поиске шифра.
_TOKEN_EDGES = ",;:()"

#: Минимальное число кириллических букв в строке названия листа.
_MIN_TITLE_LETTERS = 6

#: Строки, которые не являются названием листа: названия организаций и пометки «копировал».
_NOT_TITLE_RE = re.compile(
    r"(?i)(?<![а-яёa-z])(?:ооо|оао|зао|пао|ао|фгуп|гуп)(?![а-яёa-z])"
    r"|обществ[а-яё]*\s+с\s+ограниченн"
    r"|копировал"
)

#: Допуск по вертикали при отсечении слов штампа.
_STAMP_TOP_TOL = 2.0

#: Допуск по горизонтали при отсечении слов штампа.
_STAMP_LEFT_TOL = 5.0

#: Допуск по вертикали при поиске шифра листа.
_CODE_TOP_TOL = 100.0

#: Тип объекта pdfplumber, к которому относится символ.
_CHAR_TYPE = "char"

#: Меньше этого числа слов содержимого — текстового слоя, похоже, нет.
_MIN_CONTENT_WORDS = 40

#: Доля площади страницы, которую должны покрывать картинки.
_IMAGE_AREA_SHARE = 0.25

#: Столько векторных объектов (кривых, линий, прямоугольников) считается рисунком.
_MIN_VECTOR_OBJECTS = 300


class StampInfo(BaseModel):
    """Результат отсечения штампа от содержимого листа.

    Attributes:
        content_words: Слова вне области штампа (само содержимое листа).
        stamp_words: Слова области штампа.
        stamp_top: Верхняя граница строки заголовков штампа; ``None``, если
            строка заголовков не найдена.
        sheet_code: Шифр листа или ``None``.
        sheet_title: Название листа или ``None``.
    """

    content_words: list[Word] = Field(default_factory=list)
    stamp_words: list[Word] = Field(default_factory=list)
    stamp_top: float | None = None
    sheet_code: str | None = None
    sheet_title: str | None = None


def compact(s: str) -> str:
    """Компактная форма строки: строчные буквы и цифры без пробелов и знаков.

    Args:
        s: Исходный текст слова или строки.

    Returns:
        Строка только из букв и цифр в нижнем регистре.
    """
    return re.sub(r"[\W_]+", "", s.lower())


def _matches_category(value: str, category: tuple[frozenset[str], frozenset[str]]) -> bool:
    """True, когда компактная ``value`` подходит под написания категории.

    Args:
        value: Компактная форма слова или склейки слов.
        category: Пара ``(префиксы, точные написания)`` категории.

    Returns:
        True, если ``value`` начинается с одного из префиксов или равна одному
        из точных написаний.
    """
    prefixes, exact = category
    return value in exact or any(value.startswith(prefix) for prefix in prefixes)


def _category_of(text: str) -> int | None:
    """Номер категории, которой начинается ``text``, иначе ``None``."""
    value = compact(text)
    if not value:
        return None
    for index, category in enumerate(_STAMP_CATEGORIES):
        if _matches_category(value, category):
            return index
    return None


def _keyword_hits(line: list[Word]) -> list[tuple[int, float]]:
    """Категории ячеек заголовка штампа вместе с ``x0`` самого левого слова.

    Категория ищется по компактной форме отдельного слова и по компактной форме
    склейки двух соседних слов: «Кол.» + «уч» даёт «колуч», «№» + «док.» — «ндок»,
    «Н.» + «контр.» — «нконтр».

    Args:
        line: Слова одной строки, отсортированные слева направо.

    Returns:
        Пары ``(категория, x0)``: для одиночного слова это его ``x0``, для пары —
        ``x0`` левого слова.
    """
    hits: list[tuple[int, float]] = []
    for word in line:
        category = _category_of(word.text)
        if category is not None:
            hits.append((category, word.x0))
    for left, right in zip(line, line[1:], strict=False):
        category = _category_of(left.text + right.text)
        if category is not None:
            hits.append((category, left.x0))
    return hits


def _stamp_row(lines: list[list[Word]]) -> tuple[float, float] | None:
    """Найти строку заголовков штампа: самая нижняя строка с тремя категориями.

    Args:
        lines: Строки страницы сверху вниз.

    Returns:
        Пара ``(stamp_top, left_border)``: ``top`` строки и ``x0`` самого левого
        слова-ключа, либо ``None``, если такой строки нет.
    """
    best: tuple[float, float] | None = None
    for line in lines:
        hits = _keyword_hits(line)
        if len({category for category, _ in hits}) < 3:
            continue
        top = min(word.top for word in line)
        left = min(x0 for _, x0 in hits)
        if best is None or top > best[0]:
            best = (top, left)
    return best


def stamp_keyword_count(text: str) -> int:
    """Число категорий ячеек заголовка штампа, найденных в тексте.

    Текст разбирается как строка штампа: категория ищется по компактной форме
    отдельного слова и по компактной форме склейки двух соседних слов, поэтому
    «Кол.» + «уч» даёт «колуч», а «Н.» + «контр.» — «нконтр».

    Args:
        text: Текст строки документа.

    Returns:
        Число различных категорий заголовка штампа в ``text``.
    """
    words = [Word(text=piece, x0=index, x1=index + 1.0, top=0.0, bottom=1.0)
             for index, piece in enumerate(text.split())]
    return len({category for category, _ in _keyword_hits(words)})


def _token(word: Word) -> str:
    """Токен слова: текст без обрезаемых по краям знаков препинания."""
    return word.text.strip(_TOKEN_EDGES)


def _sheet_code(words: list[Word]) -> str | None:
    """Шифр листа: самый длинный токен, подходящий под правило шифра.

    Args:
        words: Слова области штампа.

    Returns:
        Шифр листа или ``None``.
    """
    best: str | None = None
    for word in words:
        token = _token(word)
        if not _SHEET_CODE_RE.match(token):
            continue
        if best is None or len(token) > len(best):
            best = token
    return best


def _cyrillic_count(text: str) -> int:
    """Число кириллических букв в тексте."""
    return sum(1 for char in text if "а" <= char.lower() <= "я" or char.lower() == "ё")


def _title_candidate(line: list[Word]) -> tuple[float, int, str] | None:
    """Кандидат на название листа из одной строки слов или ``None``.

    Строка подходит, если в ней нет категорий заголовка штампа и шифра листа, а
    число кириллических букв не меньше :data:`_MIN_TITLE_LETTERS`.

    Args:
        line: Слова строки слева направо.

    Returns:
        Тройка ``(средний размер шрифта, длина текста, текст)``.
    """
    if not line or _keyword_hits(line):
        return None
    text = " ".join(word.text for word in line)
    if _cyrillic_count(text) < _MIN_TITLE_LETTERS:
        return None
    if _NOT_TITLE_RE.search(text):
        return None
    if any(_SHEET_CODE_RE.match(_token(word)) for word in line):
        return None
    sizes = [word.size or 0.0 for word in line]
    return (sum(sizes) / len(sizes), len(text), text)


def _best_title(lines: list[list[Word]]) -> str | None:
    """Название листа: строка с наибольшим средним размером шрифта.

    При равном среднем размере выбирается более длинная строка.

    Args:
        lines: Строки сверху вниз.

    Returns:
        Название листа или ``None``.
    """
    best: tuple[float, int, str] | None = None
    for line in lines:
        candidate = _title_candidate(line)
        if candidate is None:
            continue
        if best is None or candidate[:2] > best[:2]:
            best = candidate
    return best[2] if best else None


def _sheet_title(lines: list[list[Word]]) -> str | None:
    """Название листа: строка с наибольшим средним размером шрифта.

    Подходят только строки без категорий заголовка штампа и без шифра листа, в
    которых не меньше :data:`_MIN_TITLE_LETTERS` кириллических букв. При равном
    среднем размере выбирается более длинная строка.

    Args:
        lines: Строки области штампа сверху вниз.

    Returns:
        Название листа или ``None``.
    """
    return _best_title(lines)


def split_stamp(words: list[Word]) -> StampInfo:
    """Отделить слова штампа от содержимого листа.

    Строка заголовков штампа ищется как строка, в которой встречается не менее
    трёх категорий ячеек; при нескольких таких строках берётся самая нижняя. Всё,
    что находится правее и ниже этой строки, относится к штампу; строки таблицы
    над штампом остаются содержимым листа.

    Args:
        words: Слова страницы в пунктах PDF.

    Returns:
        Разметка листа: слова содержимого, слова штампа, ``stamp_top``, шифр и
        название листа.
    """
    lines = group_lines(words)
    row = _stamp_row(lines)
    if row is None:
        return StampInfo(content_words=list(words))

    stamp_top, left_border = row
    stamp_words = [
        word
        for word in words
        if word.top >= stamp_top - _STAMP_TOP_TOL and word.x0 >= left_border - _STAMP_LEFT_TOL
    ]
    content_words = [word for word in words if word not in stamp_words]

    # Шифр и название ищутся и выше строки заголовков штампа: в форме штампа
    # графа шифра стоит в его верхней части.
    area = [
        word
        for word in words
        if word.x0 >= left_border and word.top >= stamp_top - _CODE_TOP_TOL
    ]
    inside = [word for word in stamp_words if word.x0 >= left_border]
    # Название — сначала внутри штампа; выше строки штампа — только если внутри нет:
    # над штампом часто стоит спецификация, её строки названием листа не считаются.
    title = _sheet_title(group_lines(inside)) or _sheet_title(group_lines(area))

    return StampInfo(
        content_words=content_words,
        stamp_words=stamp_words,
        stamp_top=stamp_top,
        sheet_code=_sheet_code(area),
        sheet_title=title,
    )


#: Допуск совпадения координаты соседних отрезков линий, в пунктах.
_RULE_TOL = 1.0

#: Максимальный разрыв между соседними отрезками одной линии, в пунктах.
_RULE_GAP = 3.0

#: Типы границ отрезка, нужные для сортировки и склейки.
_Ends = tuple[float, float]


def _cluster_key(rule: Rule, horizontal: bool) -> float:
    """Координата, по которой отрезок относится к своей линии.

    Args:
        rule: Отрезок линии.
        horizontal: True для горизонтальных отрезков, False для вертикальных.

    Returns:
        ``top`` для горизонтальных отрезков, ``x0`` для вертикальных.
    """
    return rule.top if horizontal else rule.x0


def _rule_ends(rule: Rule, horizontal: bool) -> _Ends:
    """Начало и конец отрезка вдоль его оси.

    Args:
        rule: Отрезок линии.
        horizontal: True для горизонтальных отрезков, False для вертикальных.

    Returns:
        Пара ``(начало, конец)``: ``x0``/``x1`` или ``top``/``bottom``.
    """
    return (rule.x0, rule.x1) if horizontal else (rule.top, rule.bottom)


def _cluster_rules(rules: list[Rule], horizontal: bool) -> list[list[Rule]]:
    """Разбить отрезки на кластеры по совпадающей координате.

    Отрезок попадает в кластер, если его координата (:data:`_cluster_key`) отличается
    от координаты первого отрезка кластера не более чем на :data:`_RULE_TOL`. Внутри
    кластера отрезки сортируются вдоль своей оси, поэтому результат не зависит от
    порядка входных отрезков.

    Args:
        rules: Отрезки линий одной ориентации.
        horizontal: True для горизонтальных отрезков, False для вертикальных.

    Returns:
        Кластеры в порядке появления их первого отрезка; внутри — отсортированные
        отрезки.
    """
    clusters: list[list[Rule]] = []
    for rule in rules:
        key = _cluster_key(rule, horizontal)
        for cluster in clusters:
            if abs(key - _cluster_key(cluster[0], horizontal)) <= _RULE_TOL:
                cluster.append(rule)
                break
        else:
            clusters.append([rule])

    for cluster in clusters:
        cluster.sort(key=lambda item: _rule_ends(item, horizontal))
    return clusters


def _chain_rules(group: list[Rule], horizontal: bool) -> list[Rule]:
    """Склеить отсортированные отрезки кластера в цепочку.

    Отрезок присоединяется к текущему, если разрыв между накопленным концом и его
    началом не больше :data:`_RULE_GAP`; иначе начинается новая линия.

    Args:
        group: Отрезки одного кластера, отсортированные вдоль оси.
        horizontal: True для горизонтальных отрезков, False для вертикальных.

    Returns:
        Склеенные отрезки.
    """
    chains: list[list[Rule]] = []
    for rule in group:
        start, end = _rule_ends(rule, horizontal)
        if chains:
            chain = chains[-1]
            _, chain_end = _rule_ends(chain[-1], horizontal)
            if start - chain_end <= _RULE_GAP:
                chain.append(rule)
                continue
        chains.append([rule])

    merged: list[Rule] = []
    for chain in chains:
        if horizontal:
            top = sum(rule.top for rule in chain) / len(chain)
            bottom = sum(rule.bottom for rule in chain) / len(chain)
            merged.append(
                Rule(
                    x0=min(rule.x0 for rule in chain),
                    x1=max(rule.x1 for rule in chain),
                    top=top,
                    bottom=bottom,
                )
            )
        else:
            x0 = sum(rule.x0 for rule in chain) / len(chain)
            x1 = sum(rule.x1 for rule in chain) / len(chain)
            merged.append(
                Rule(
                    x0=x0,
                    x1=x1,
                    top=min(rule.top for rule in chain),
                    bottom=max(rule.bottom for rule in chain),
                )
            )
    return merged


def merge_rules(rules: list[Rule], horizontal: bool) -> list[Rule]:
    """Склеить соседние отрезки линий в более длинные.

    Отрезки сначала разбиваются на кластеры по совпадающей координате (``top`` для
    горизонтальных, ``x0`` для вертикальных, допуск :data:`_RULE_TOL`), внутри
    кластера сортируются вдоль оси и склеиваются цепочкой, пока разрыв между
    накопленным концом и началом следующего отрезка не больше
    :data:`_RULE_GAP`.

    Args:
        rules: Отрезки линий одной ориентации.
        horizontal: True для горизонтальных отрезков, False для вертикальных.

    Returns:
        Склеенные отрезки; порядок не зависит от порядка входных отрезков.
    """
    if not rules:
        return []

    merged: list[Rule] = []
    for cluster in _cluster_rules(rules, horizontal):
        merged.extend(_chain_rules(cluster, horizontal))
    return merged


def _fix_line_words(line: list[Word]) -> list[Word]:
    """Починить кракозябру в словах одной строки, сохранив их количество.

    Текст строки склеивается через пробел, чинится целиком и снова разбирается по
    пробелам. Если число слов не совпало, каждое слово чинится отдельно.

    Args:
        line: Слова строки слева направо.

    Returns:
        Те же слова с исправленным текстом.
    """
    texts = [word.text for word in line]
    pieces = fix_mojibake(" ".join(texts)).split(" ")
    if len(pieces) != len(texts):
        return [Word(**{**word.model_dump(), "text": fix_mojibake(word.text)}) for word in line]
    return [Word(**{**word.model_dump(), "text": piece}) for word, piece in zip(line, pieces, strict=True)]


#: Символы одной вертикальной строки: разница по x не больше, в пунктах.
_ROTATED_LINE_TOL = 2.0

#: Зазор между символами вертикальной строки, который считается пробелом, в долях кегля.
_ROTATED_SPACE_SHARE = 0.25

#: Зазор между соседними строками одной вертикальной надписи, в долях кегля.
_ROTATED_LEADING = 0.8

#: Наибольший наклон вертикального текста: доля от поворота ровно на 90°.
_ROTATED_SLOPE = 0.05


def _words_of(page: pdfplumber.page.Page) -> list[Word]:
    """Слова страницы с размером шрифта.

    ``use_text_flow=True`` заставляет pdfplumber идти по потоку текста, а не
    группировать символы только по близости координат: строки, нарисованные
    посимвольно со сдвигом, не склеиваются в одно слово.
    """
    return [
        Word(
            text=item["text"],
            x0=item["x0"],
            x1=item["x1"],
            top=item["top"],
            bottom=item["bottom"],
            size=item.get("size"),
        )
        for item in page.extract_words(extra_attrs=["size"], use_text_flow=True)
    ]


def _rotated_lines(chars: list[dict[str, Any]], upwards: bool) -> list[Word]:
    """Собрать символы, повёрнутые в одну сторону, в вертикальные строки.

    Args:
        chars: Символы одного направления.
        upwards: True, когда текст читается снизу вверх.
    """
    columns: list[list[dict[str, Any]]] = []
    for char in sorted(chars, key=lambda item: item["x0"]):
        if columns and char["x0"] - columns[-1][0]["x0"] <= _ROTATED_LINE_TOL:
            columns[-1].append(char)
        else:
            columns.append([char])

    lines: list[Word] = []
    for column in columns:
        column.sort(key=lambda item: -item["bottom"] if upwards else item["top"])
        runs: list[list[dict[str, Any]]] = []
        for char in column:
            previous = runs[-1][-1] if runs else None
            gap = 0.0
            if previous is not None:
                gap = previous["top"] - char["bottom"] if upwards else char["top"] - previous["bottom"]
            if previous is None or gap > char["size"]:
                runs.append([char])
                continue
            # Пробел не всегда записан символом: заметный зазор тоже разделяет слова.
            if gap > _ROTATED_SPACE_SHARE * char["size"]:
                runs[-1].append({**char, "text": f" {char['text']}"})
            else:
                runs[-1].append(char)
        for run in runs:
            text = " ".join("".join(char["text"] for char in run).split())
            if any(char.isalpha() for char in text):
                lines.append(
                    Word(
                        text=fix_mojibake(text),
                        x0=min(char["x0"] for char in run),
                        x1=max(char["x1"] for char in run),
                        top=min(char["top"] for char in run),
                        bottom=max(char["bottom"] for char in run),
                        size=run[0]["size"],
                    )
                )
    # Строки одной надписи идут слева направо, если текст читается снизу вверх.
    return sorted(lines, key=lambda word: word.x0 if upwards else -word.x0)


def _same_label(first: Word, second: Word, v_rules: list[Rule]) -> bool:
    """True, когда две вертикальные строки — одна надпись в одной ячейке."""
    left, right = sorted((first, second), key=lambda word: word.x0)
    size = max(first.size or 0.0, second.size or 0.0)
    if right.x0 - left.x1 > _ROTATED_LEADING * size:
        return False
    top, bottom = max(first.top, second.top), min(first.bottom, second.bottom)
    if bottom <= top:
        return False
    middle = (left.x0 + left.x1) / 2, (right.x0 + right.x1) / 2
    return not any(
        middle[0] < rule.x0 < middle[1] and rule.top < bottom and rule.bottom > top for rule in v_rules
    )


def rotated_words(page: pdfplumber.page.Page, v_rules: list[Rule] | None = None) -> list[Word]:
    """Надписи страницы, повёрнутые на 90° в любую сторону, в порядке чтения.

    Args:
        page: Страница pdfplumber.
        v_rules: Вертикальные линии: через них строки одной надписи не склеиваются.

    Returns:
        Надписи; многострочная надпись — одно слово с пробелами внутри.
    """
    if all(char["upright"] for char in page.chars):
        return []
    turned = page.filter(lambda obj: obj["object_type"] == _CHAR_TYPE and not obj["upright"])
    chars = turned.dedupe_chars(tolerance=1).chars
    labels: list[Word] = []
    for upwards in (True, False):
        # Наклонный текст (надписи вдоль трасс) в шапках не встречается.
        side = [
            char
            for char in chars
            if abs(char["matrix"][0]) < _ROTATED_SLOPE * abs(char["matrix"][1])
            and (char["matrix"][1] > 0) is upwards
        ]
        merged: list[list[Word]] = []
        for line in _rotated_lines(side, upwards):
            for label in merged:
                if _same_label(label[-1], line, v_rules or []):
                    label.append(line)
                    break
            else:
                merged.append([line])
        labels.extend(_label_of(label) for label in merged)
    return labels


def _label_of(lines: list[Word]) -> Word:
    """Одна надпись из вертикальных строк; перенос слова склеивается."""
    text = ""
    for line in lines:
        text = text[:-1] + line.text if text.endswith("-") else f"{text} {line.text}".strip()
    return Word(
        text=text,
        x0=min(line.x0 for line in lines),
        x1=max(line.x1 for line in lines),
        top=min(line.top for line in lines),
        bottom=max(line.bottom for line in lines),
        size=lines[0].size,
    )


def _rules_of(page: pdfplumber.page.Page) -> tuple[list[Rule], list[Rule]]:
    """Горизонтальные и вертикальные отрезки линий страницы."""
    h_rules = merge_rules(
        [
            Rule(x0=edge["x0"], x1=edge["x1"], top=edge["top"], bottom=edge["top"])
            for edge in page.horizontal_edges
        ],
        horizontal=True,
    )
    v_rules = merge_rules(
        [
            Rule(x0=edge["x0"], x1=edge["x1"], top=edge["top"], bottom=edge["bottom"])
            for edge in page.vertical_edges
        ],
        horizontal=False,
    )
    return h_rules, v_rules


#: Букв и цифр на листе, начиная с которых отсутствие кириллицы подозрительно.
_MIN_PLAIN_CHARS = 30


def _undecoded_words(page: pdfplumber.page.Page) -> list[Word] | None:
    """Слова листа, на котором pdfplumber не нашёл ни одной русской буквы.

    ``None``, если русские буквы есть, текста мало или восстановить его не удалось.
    """
    texts = [char["text"] for char in page.chars]
    if sum(len(text.strip()) > 0 for text in texts) < _MIN_PLAIN_CHARS:
        return None
    if any("а" <= char <= "я" for text in texts for char in text.lower()):
        return None
    if fix_mojibake(line := "".join(texts)) != line:
        return None
    path = getattr(page.pdf, "path", None)
    return repaired_words(path, page.page_number) if path is not None else None


def layout_from_pdf_page(
    page: pdfplumber.page.Page, number: int, needs_encoding_fix: bool = True
) -> PageLayout:
    """Разметка страницы pdfplumber: слова, линии, штамп и шифр листа.

    Повёрнутые символы в обычные слова не попадают (боковые поля штампа читаются задом
    наперёд), а собираются отдельно (:func:`rotated_words`) для шапок таблиц;
    дублирующиеся символы объединяются, а текст всегда чинится строками целиком:
    :func:`~tender.pdf.layout.fix_mojibake` не меняет обычный кириллический и
    английский текст, поэтому починка безопасна для любой страницы.

    Args:
        page: Страница pdfplumber.
        number: Номер листа.
        needs_encoding_fix: Оставлен для совместимости вызовов; на поведение не
            влияет, текст чинится всегда.

    Returns:
        Разметка листа без слов штампа.
    """
    # Фильтр применяется ко всем объектам страницы, поэтому тип проверяется явно.
    cleaned = (
        page.filter(lambda obj: obj["object_type"] != _CHAR_TYPE or obj["upright"])
        .dedupe_chars(tolerance=1)
    )

    words = _undecoded_words(page) or _words_of(cleaned)
    words = [word for line in group_lines(words) for word in _fix_line_words(line)]

    h_rules, v_rules = _rules_of(page)
    info = split_stamp(words)

    return PageLayout(
        number=number,
        width=page.width,
        height=page.height,
        words=info.content_words,
        rotated_words=rotated_words(page, v_rules),
        h_rules=h_rules,
        v_rules=v_rules,
        stamp_words=info.stamp_words,
        stamp_top=info.stamp_top,
        sheet_code=info.sheet_code,
        sheet_title=info.sheet_title,
    )


def _image_area(page: pdfplumber.page.Page) -> float:
    """Суммарная площадь картинок страницы в пунктах, с обрезкой по краям листа.

    Args:
        page: Страница pdfplumber.

    Returns:
        Сумма площадей картинок; пересечения картинок не вычитаются.
    """
    area = 0.0
    for image in page.images:
        width = min(image["x1"], page.width) - max(image["x0"], 0.0)
        height = min(image["bottom"], page.height) - max(image["top"], 0.0)
        area += max(0.0, width) * max(0.0, height)
    return area


def page_needs_ocr(page: pdfplumber.page.Page, layout: PageLayout) -> bool:
    """Страница, где содержимое — картинка или текст, нарисованный линиями, а текстовый слой есть только в штампе.

    Args:
        page: Страница pdfplumber.
        layout: Разметка страницы; учитываются только слова содержимого
            (:attr:`~tender.pdf.layout.PageLayout.words`), слова штампа не считаются.

    Returns:
        True, если слов содержимого меньше :data:`_MIN_CONTENT_WORDS` и при этом
        картинки покрывают не меньше :data:`_IMAGE_AREA_SHARE` площади страницы
        либо векторных объектов не меньше :data:`_MIN_VECTOR_OBJECTS`.
    """
    page_area = page.width * page.height
    if page_area <= 0.0:
        return False
    if len([word for word in layout.words if word.text.strip()]) >= _MIN_CONTENT_WORDS:
        return False
    if _image_area(page) >= _IMAGE_AREA_SHARE * page_area:
        return True
    vectors = len(page.curves) + len(page.lines) + len(page.rects)
    return vectors >= _MIN_VECTOR_OBJECTS


def layout_from_words(
    words: list[Word],
    number: int,
    width: float,
    height: float,
    ocr: bool = True,
    h_rules: list[Rule] | None = None,
    v_rules: list[Rule] | None = None,
) -> PageLayout:
    """Разметка листа из слов распознавания; штамп отсекается.

    Args:
        words: Слова листа в пунктах PDF.
        number: Номер листа.
        width: Ширина листа в пунктах.
        height: Высота листа в пунктах.
        ocr: Признак распознавания; по умолчанию True.
        h_rules: Горизонтальные линии, найденные на картинке страницы.
        v_rules: Вертикальные линии, найденные на картинке страницы.

    Returns:
        Разметка листа.
    """
    info = split_stamp(words)
    return PageLayout(
        number=number,
        width=width,
        height=height,
        words=info.content_words,
        h_rules=merge_rules(list(h_rules or []), horizontal=True),
        v_rules=merge_rules(list(v_rules or []), horizontal=False),
        stamp_words=info.stamp_words,
        stamp_top=info.stamp_top,
        sheet_code=info.sheet_code,
        sheet_title=info.sheet_title,
        ocr=ocr,
    )
