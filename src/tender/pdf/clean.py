"""Чистка разметки листа: отсечение штампа, шифр и название листа.

Модуль работает только с координатами слов (``Word``) и не читает файлы: все
функции чистые, поэтому их удобно проверять синтетическими наборами слов.
"""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

from tender.pdf.layout import Word, group_lines

__all__ = [
    "StampInfo",
    "compact",
    "split_stamp",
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

#: Категории, которые ищутся только по склейке двух соседних слов.
_JOINED_CATEGORIES: tuple[tuple[frozenset[str], frozenset[str]], ...] = (
    (frozenset({"колуч"}), frozenset()),
    (frozenset({"ндок", "nдок"}), frozenset()),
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

#: Допуск по вертикали при отсечении слов штампа.
_STAMP_TOP_TOL = 2.0

#: Допуск по горизонтали при отсечении слов штампа.
_STAMP_LEFT_TOL = 5.0

#: Допуск по вертикали при поиске шифра листа.
_CODE_TOP_TOL = 100.0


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


def _categories(line: list[Word]) -> set[int]:
    """Категории ячеек заголовка штампа в строке слов.

    Учитываются и отдельные слова, и склейки двух соседних слов: «Кол.» + «уч»
    даёт «колуч», «№ док.» — «ндок».

    Args:
        line: Слова одной строки, отсортированные слева направо.

    Returns:
        Номера найденных категорий.
    """
    found: set[int] = set()
    for word in line:
        category = _category_of(word.text)
        if category is not None:
            found.add(category)
    for left, right in zip(line, line[1:], strict=False):
        joined = compact(left.text + right.text)
        if not joined:
            continue
        for index, category in enumerate(_JOINED_CATEGORIES):
            if _matches_category(joined, category):
                found.add(index)
    return found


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
        if len(_categories(line)) < 3:
            continue
        top = min(word.top for word in line)
        left = min(word.x0 for word in line if _category_of(word.text) is not None)
        if best is None or top > best[0]:
            best = (top, left)
    return best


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
    best: tuple[float, int, str] | None = None
    for line in lines:
        if not line or _categories(line):
            continue
        text = " ".join(word.text for word in line)
        if _cyrillic_count(text) < _MIN_TITLE_LETTERS:
            continue
        if any(_SHEET_CODE_RE.match(_token(word)) for word in line):
            continue
        sizes = [word.size or 0.0 for word in line]
        average = sum(sizes) / len(sizes)
        candidate = (average, len(text), text)
        if best is None or candidate[:2] > best[:2]:
            best = candidate
    return best[2] if best else None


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

    area = [
        word
        for word in stamp_words
        if word.x0 >= left_border and word.top >= stamp_top - _CODE_TOP_TOL
    ]
    area_lines = group_lines(area)

    return StampInfo(
        content_words=content_words,
        stamp_words=stamp_words,
        stamp_top=stamp_top,
        sheet_code=_sheet_code(area),
        sheet_title=_sheet_title(area_lines),
    )
