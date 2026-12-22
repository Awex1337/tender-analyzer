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
    "group_rows",
    "layout_text",
]

# Символы U+00C0..U+00FF: латиница с диакритикой, в которой обычно и прячется кракозябра.
_SUSPICIOUS_RANGE = range(0x00C0, 0x0100)

# Символы, которые в cp1251 читаются как «Ч», «ч», «Ё», «ё», но в Latin-1 выглядят иначе.
_SYMBOLS = {"\u00d7": "\u0427", "\u00f7": "\u0447", "\u00a8": "\u0401", "\u00b8": "\u0451"}

# Символы, которые не чинятся по таблице, но могут стоять рядом с исправленным словом.
_SYMBOL_CHARS = frozenset(_SYMBOLS)

# Символы, которые чинятся только между двумя кириллическими буквами.
_CYR_BETWEEN = frozenset(_SYMBOLS)

# Буквенные последовательности (без цифр, пробелов и символов таблицы) — их чинят целиком.
_LETTER_RUN_RE = re.compile(rf"[^\W\d_{re.escape(''.join(_SYMBOL_CHARS))}]+")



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
    """Содержимое страницы без штампа.

    Повёрнутый текст лежит отдельно, в ``rotated_words``: каждая надпись — одно слово.
    Он нужен только шапкам таблиц, где узкие графы подписывают вертикально.
    """

    number: int
    width: float
    height: float
    words: list[Word] = Field(default_factory=list)
    rotated_words: list[Word] = Field(default_factory=list)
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


def _is_cyrillic_letter(char: str) -> bool:
    """True, когда символ — кириллическая буква: 'А'..'я' либо 'Ё'/'ё'.

    Латиница, цифры, пробелы и знаки препинания кириллицей не считаются.
    """
    return "А" <= char <= "я" or char in "Ёё"


def _fix_symbols_between_cyrillic(line: str) -> str:
    """Заменить «×», «÷», «¨», «¸», если символ строго между двумя кириллицами.

    Проход по строке одиночный: заменённые символы не проверяются повторно.
    Соседи ищутся в исходной строке, поэтому «у÷асток» и «выклю÷атель» чинятся
    целиком за один проход.

    Args:
        line: Строка после основных правил починки кракозябры.

    Returns:
        Строка той же длины с заменёнными символами.
    """
    chars = list(line)
    for index in range(1, len(chars) - 1):
        if chars[index] not in _CYR_BETWEEN:
            continue
        if not _is_cyrillic_letter(chars[index - 1]) or not _is_cyrillic_letter(chars[index + 1]):
            continue
        try:
            chars[index] = bytes([ord(chars[index])]).decode("cp1251")
        except UnicodeDecodeError:
            continue
    return "".join(chars)


def _fix_run(run: str) -> str | None:
    """Починить одну буквенную последовательность по правилам модуля.

    Чинятся только последовательности со смешанной кириллицей и сплошные
    подозрительные (длина >= 2 и все символы из U+00C0..U+00FF). Одиночная
    подозрительная буква остаётся на решение второго прохода.

    Args:
        run: Буквенная последовательность из строки.

    Returns:
        Починенная последовательность (длина равна длине ``run``) или ``None``,
        когда последовательность не меняется.
    """
    suspicious = [char for char in run if _is_suspicious(char)]
    if not suspicious:
        return None
    if any(_is_cyrillic(char) for char in run):
        # В слове есть кириллица: чиним только подозрительные символы.
        return "".join(_decode_cp1251(char) if _is_suspicious(char) else char for char in run)
    if len(run) >= 2 and len(suspicious) == len(run):
        # Сплошная кракозябра: чиним всю последовательность.
        return "".join(_decode_cp1251(char) for char in run)
    return None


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
            # Соседняя цифра означает, что символ — часть числа, а не буквенный префикс:
            # проверяем обе стороны, потому что цифра может стоять и слева, и справа.
            neighbours = (index - 1, index + 1)
            if any(
                0 <= neighbour < len(chars) and chars[neighbour].isdigit()
                for neighbour in neighbours
            ):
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
    runs = [(match.start(), match.end(), match.group()) for match in _LETTER_RUN_RE.finditer(line)]

    # Первый проход: смешанные с кириллицей и сплошные подозрительные последовательности.
    results: list[str | None] = []
    fixed: list[tuple[int, int]] = []
    for start, end, run in runs:
        result = _fix_run(run)
        results.append(result)
        if result is not None:
            fixed.append((start, end))

    # Второй проход: одиночные подозрительные буквы чинятся, только если в строке
    # уже было исправление, иначе настоящая латиница (Café) и знаки (Ø) не трогаются.
    if fixed:
        for (start, end, run), result in zip(runs, results, strict=True):
            if result is None and len(run) == 1 and _is_suspicious(run):
                results[runs.index((start, end, run))] = _decode_cp1251(run)
                fixed.append((start, end))

    pieces: list[str] = []
    position = 0
    for (start, end, _), result in zip(runs, results, strict=True):
        pieces.append(line[position:start])
        pieces.append(result if result is not None else line[start:end])
        position = end
    pieces.append(line[position:])

    return _fix_symbols_between_cyrillic(_fix_symbols("".join(pieces), fixed))


def group_lines(words: list[Word], tol: float = 2.0) -> list[list[Word]]:
    """Разбить слова на строки по координате ``top``.

    Слова, у которых ``top`` отличается от среднего ``top`` текущей строки не более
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


def group_rows(words: list[Word], overlap: float = 0.5) -> list[list[Word]]:
    """Разбить слова на строки по перекрытию по высоте.

    Слово идёт в строку, если оно перекрывается по вертикали с полосой строки не
    меньше чем на ``overlap`` своей высоты (или высоты полосы). Так в одну строку
    попадают слова разной высоты — цифры и строчные буквы после OCR.

    Args:
        words: Слова.
        overlap: Доля высоты, которой слово должно перекрываться со строкой.

    Returns:
        Строки сверху вниз, слова внутри строки слева направо.
    """
    lines: list[list[Word]] = []
    bands: list[list[float]] = []
    for word in sorted(words, key=lambda item: ((item.top + item.bottom) / 2, item.x0)):
        height = max(word.bottom - word.top, 0.1)
        if lines:
            top, bottom = bands[-1]
            common = min(bottom, word.bottom) - max(top, word.top)
            if common >= overlap * min(height, max(bottom - top, 0.1)):
                lines[-1].append(word)
                bands[-1] = [min(top, word.top), max(bottom, word.bottom)]
                continue
        lines.append([word])
        bands.append([word.top, word.bottom])
    return [sorted(line, key=lambda item: item.x0) for line in lines]


def layout_text(words: list[Word]) -> str:
    """Собрать текст страницы: слова через пробел, строки через перевод строки."""
    return "\n".join(" ".join(word.text for word in line) for line in group_lines(words))
