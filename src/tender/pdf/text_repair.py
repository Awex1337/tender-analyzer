"""Чтение листов, кириллицу которых pdfplumber не раскодировал.

Часть чертёжных программ (библиотека Haru) пишет в PDF коды символов байтами UTF-8:
у «П» код ``D0 9F``. pdfplumber такие символы молча пропускает, и лист с обычным текстом
выглядит сканом без кириллицы. pypdfium2 отдаёт и код, и место символа, поэтому текст
восстанавливается точно, без распознавания картинки.
"""

from __future__ import annotations

import logging
from pathlib import Path

from tender.pdf.layout import Word

__all__ = ["decode_char", "repaired_words"]

_LOG = logging.getLogger(__name__)

#: Первый код, который может быть двухбайтовым символом UTF-8.
_FIRST_MULTIBYTE = 0xC280

#: Меньше восстановленных кириллических букв — лист не тот случай.
_MIN_LETTERS = 20

#: Доля кириллицы среди букв: в восстановленном тексте её не меньше.
_MIN_SHARE = 0.2

#: Зазор между символами, который считается пробелом, в долях высоты символа.
_SPACE_SHARE = 0.35

#: Сдвиг символа по высоте, который означает новую строку, в долях высоты.
_LINE_SHARE = 0.5


def decode_char(code: int) -> str:
    """Символ по коду: байты UTF-8 раскодируются, обычный код Юникода остаётся как есть."""
    if code >= _FIRST_MULTIBYTE:
        try:
            text = code.to_bytes((code.bit_length() + 7) // 8, "big").decode("utf-8")
        except UnicodeDecodeError:
            text = ""
        if len(text) == 1:
            return text
    return chr(code) if 0 < code < 0x110000 else ""


def _is_cyrillic(char: str) -> bool:
    return "а" <= char.lower() <= "я" or char in "ёЁ"


def _join(chars: list[tuple[str, tuple[float, float, float, float]]]) -> list[Word]:
    """Собрать символы в слова в порядке, в котором они нарисованы."""
    words: list[Word] = []
    for char, (x0, top, x1, bottom) in chars:
        if not char or char.isspace():
            words.append(Word(text="", x0=x1, x1=x1, top=top, bottom=bottom))
            continue
        last = words[-1] if words else None
        size = max(bottom - top, 1.0)
        near = (
            last is not None
            and last.text
            and abs(last.top - top) <= size * _LINE_SHARE
            and -size * _LINE_SHARE <= x0 - last.x1 <= size * _SPACE_SHARE
        )
        if near and last is not None:
            words[-1] = Word(
                text=last.text + char,
                x0=min(last.x0, x0),
                x1=max(last.x1, x1),
                top=min(last.top, top),
                bottom=max(last.bottom, bottom),
                size=last.size,
            )
        else:
            words.append(Word(text=char, x0=x0, x1=x1, top=top, bottom=bottom, size=size))
    return [word for word in words if word.text]


def repaired_words(path: Path, number: int) -> list[Word] | None:
    """Слова листа ``number`` (с 1) с восстановленной кириллицей.

    Returns:
        ``None``, если кириллицы на листе нет и так или файл не открылся:
        тогда лист читается обычным путём.
    """
    try:
        import pypdfium2 as pdfium
        import pypdfium2.raw as raw

        document = pdfium.PdfDocument(str(path))
        try:
            page = document[number - 1]
            text_page = page.get_textpage()
            count = text_page.count_chars()
            codes = [raw.FPDFText_GetUnicode(text_page.raw, index) for index in range(count)]
            texts = [decode_char(code) for code in codes]
            cyrillic = sum(_is_cyrillic(char) for char in texts if char)
            letters = sum(char.isalpha() for char in texts if char)
            if cyrillic < _MIN_LETTERS or cyrillic < letters * _MIN_SHARE:
                return None
            height = page.get_height()
            chars = []
            for index, char in enumerate(texts):
                left, low, right, high = text_page.get_charbox(index, loose=True)
                chars.append((char, (left, height - high, right, height - low)))
            return _join(chars)
        finally:
            document.close()
    except Exception as error:  # noqa: BLE001 - починка текста не должна ронять разбор.
        _LOG.warning("не удалось восстановить текст листа %s: %s", number, error)
        return None
