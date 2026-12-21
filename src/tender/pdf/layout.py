"""Разбор геометрической разметки страницы PDF.

Модуль описывает страницу как набор слов и линий в пунктах PDF: координаты
``top``/``bottom`` отсчитываются от верхней границы страницы (соглашение
pdfplumber). Здесь же чинится текст, прочитанный как cp1251, но интерпретированный
как Latin-1 (типичная кракозябра в старых сканированных чертежах).
"""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

__all__ = [
    "PageLayout",
    "Rule",
    "Word",
    "fix_mojibake",
    "group_lines",
    "layout_text",
]

# Символы U+00C0..U+00FF: латиница с диакритикой, в которой обычно и прячется кракозябра.
_SUSPICIOUS_RANGE = range(0x00C0, 0x0100)

# Буквенные последовательности (без цифр и пробелов) — именно их чинят целиком.
_LETTER_RUN_RE = re.compile(r"[^\W\d_]+")

# Символы, которые в cp1251 читаются как «Ч», «ч», «Ё», «ё», но в Latin-1 выглядят иначе.
_SYMBOLS = {"\u00d7": "\u0427", "\u00f7": "\u0447", "\u00a8": "\u0401", "\u00b8": "\u0451"}

# Символы, которые не чинятся по таблице, но могут стоять рядом с исправленным словом.
_SYMBOL_CHARS = frozenset(_SYMBOLS)

# Латинские буквы с диакритикой, которые в cp1251 дают кириллицу: в настоящем латинском
# слове (Café, naïve) они встречаются чаще, чем в кракозябре, поэтому одиночную такую
# букву не чиним, если в прогоне нет других подозрительных символов.
_LATIN_GUARDED = frozenset("\u00e8\u00e9\u00ea\u00e2\u00e0\u00e7\u00f1\u00f5\u00ef")

# Символы, которые в латинице означают диаметр и т.п., а в cp1251 — кириллические буквы.
# Одиночные такие символы не чиним: в инженерных надписях они встречаются как знаки.
_LATIN_SIGNS = frozenset("\u00d8\u00f8")


class Word(BaseModel):
    """Слово на странице в пунктах PDF."""

    text: str
    x0: float
    x1: float
    top: float
    bottom: float
    size: float | None = None


class Rule(BaseModel):
    """Отрезок линии: рамка таблицы, линия под заголовком и тали."""

    x0: float
    x1: float
    top: float
    bottom: float


class PageLayout(BaseModel):
    """Содержимое страницы без штампа и без повёрнутого текста."""

    number: int
    width: float
    height: float
    words: list[Word] = Field(default_factory=list)
    h_rules: list[Rule] = Field(default_factory=list)
    v_rules: list[Rule] = Field(default_factory=list)
    stamp_words: list[Word] = Field(default_factory=list)
    stamp_top: float | None = None
    sheet_code: str | None = None
    sheet_title: str | None = None
    ocr: bool = False


def _is_suspicious(char: str) -> bool:
    """True, когда символ попадает в диапазон U+00C0..U+00FF."""
    return ord(char) in _SUSPICIOUS_RANGE


def _decode_cp1251(char: str) -> str:
    """Один символ в один символ: байт ``char`` перечитывается как cp1251."""
    try:
        return bytes([ord(char)]).decode("cp1251")
    except UnicodeDecodeError:
        return char


def _is_cyrillic(char: str) -> bool:
    """True, когда символ относится к кириллическому блоку Юникода."""
    return "\u0400" <= char <= "\u04FF"


def _fix_run(run: str) -> str:
    """Починить одну буквенную последовательность по правилам модуля."""
    suspicious = [char for char in run if _is_suspicious(char)]
    if not suspicious:
        return run
    if any(_is_cyrillic(char) for char in run):
        # В слове есть кириллица: чиним только подозрительные символы.
        return "".join(_decode_cp1251(char) if _is_suspicious(char) else char for char in run)
    if len(run) >= 2:
        # Сплошная кракозябра: чиним всю последовательность.
        return "".join(_decode_cp1251(char) for char in run)
    # Одиночная подозрительная буква: чиним, кроме «защитных» латинских диакритик и знаков.
    char = run
    if char in _LATIN_GUARDED or char in _LATIN_SIGNS:
        return run
    return _decode_cp1251(char)


def _fix_symbols(line: str, fixed: list[tuple[int, int]]) -> str:
    """Починить символы «Ч», «ч», «Ё», «ё» рядом с исправленными последовательностями."""
    if not fixed:
        return line

    chars = list(line)
    for start, end in fixed:
        for index in (start - 1, end):
            if not 0 <= index < len(chars):
                continue
            char = chars[index]
            if char not in _SYMBOL_CHARS:
                continue
            # Соседняя цифра означает, что символ — часть числа, а не буквенный префикс.
            neighbour = chars[index - 1] if index == start - 1 else chars[end]
            if neighbour.isdigit():
                continue
            chars[index] = _SYMBOLS[char]
    return "".join(chars)


def _fix_symbols(line: str, fixed: list[tuple[int, int]]) -> str:
    """Починить символы «Ч», «ч», «Ё», «ё» рядом с исправленными последовательностями."""
    if not fixed:
        return line

    chars = list(line)
    for start, end in fixed:
        for index in (start - 1, end):
            if not 0 <= index < len(chars):
                continue
            char = chars[index]
            if char not in _SYMBOL_CHARS:
                continue
            # Соседняя цифра означает, что символ — часть числа, а не буквенный префикс.
            neighbour = chars[index - 1] if index == start - 1 else chars[end]
            if neighbour.isdigit():
                continue
            chars[index] = _SYMBOLS[char]
    return "".join(chars)


def fix_mojibake(line: str) -> str:
    """Починить строку, прочитанную как cp1251, но интерпретированную как Latin-1.

    Заменяется ровно один символ на один символ, поэтому длина строки не меняется.
    Числа, единицы измерения и обычный текст остаются без изменений.

    Args:
        line: Строка текста страницы.

    Returns:
        Строка с восстановленными буквами.
    """
    fixed: list[tuple[int, int]] = []
    pieces: list[str] = []
    position = 0

    for match in _LETTER_RUN_RE.finditer(line):
        pieces.append(line[position : match.start()])
        run = match.group()
        repaired = _fix_run(run)
        if repaired != run:
            fixed.append((match.start(), match.end()))
        pieces.append(repaired)
        position = match.end()

    pieces.append(line[position:])
    result = "".join(pieces)
    return _fix_symbols(result, fixed)


def group_lines(words: list[Word], tol: float = 2.0) -> list[list[Word]]:
    """Разбить слова на строки по координате ``top``.

    Слова, у которых ``top`` отличается от ``top`` первого слова строки не более
    чем на ``tol``, попадают в ту же строку.

    Args:
        words: Слова страницы.
        tol: Допуск совпадения по вертикали в пунктах.

    Returns:
        Строки сверху вниз, слова внутри строки слева направо.
    """
    lines: list[list[Word]] = []
    tops: list[float] = []
    for word in sorted(words, key=lambda item: (item.top, item.x0)):
        # Слово идёт в строку, если его ``top`` в допуске от среднего по строке.
        if lines and abs(word.top - sum(tops[-1]) / len(tops[-1])) <= tol:
            lines[-1].append(word)
            tops[-1].append(word.top)
        else:
            lines.append([word])
            tops.append([word.top])
    return [sorted(line, key=lambda item: item.x0) for line in lines]


def layout_text(words: list[Word]) -> str:
    """Собрать текст страницы: слова через пробел, строки через перевод строки."""
    return "\n".join(" ".join(word.text for word in line) for line in group_lines(words))
