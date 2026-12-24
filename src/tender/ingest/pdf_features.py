"""Признаки PDF-файла пакета тендера: текстовый слой, сканы и кракозябры.

Модуль только читает PDF и возвращает признаки; исключения ``pdfplumber`` не
проглатываются — их обрабатывает вызывающий код (см. :mod:`tender.ingest`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pdfplumber

from tender.pdf.spec_pages import page_may_have_spec
from tender.pdf.text_repair import repaired_words

__all__ = [
    "CYRILLIC_MIN",
    "HEAD_LIMIT",
    "MOJIBAKE_THRESHOLD",
    "SCAN_PAGE_MIN",
    "TEXT_LAYER_AVG",
    "PdfFeatures",
    "analyze_pdf",
    "cyrillic_share",
    "mojibake_ratio",
]

# Средняя длина страницы (в непробельных символах), при которой файл считается
# содержащим текстовый слой.
TEXT_LAYER_AVG = 50

# Страница короче этого порога считается сканом без текста.
SCAN_PAGE_MIN = 20

# Доля «подозрительных» латинских символов, выше которой текст считается
# кракозябрами (cp1251/koi8-ру, прочитанные как latin-1).
MOJIBAKE_THRESHOLD = 0.05

# Доля кириллицы среди букв страницы, ниже которой текстовый слой считается
# испорченным: шрифт чертежа не отдаёт русские буквы (остаются цифры и латиница)
# или кириллица заменена служебными символами. Такой странице нужен OCR.
CYRILLIC_MIN = 0.15
# Сколько символов текста первых страниц сохранять в признаках.
HEAD_LIMIT = 3000

# Границы диапазона U+00C0..U+00FF: латиница с диакритикой, в которую обычно
# выроджается кириллица при неверной кодировке.
_LATIN1_LOW = 0xC0
_LATIN1_HIGH = 0xFF


def mojibake_ratio(text: str) -> float | None:
    """Доля символов U+00C0..U+00FF среди всех буквенных символов ``text``.

    Returns:
        Отношение ``bad`` к числу буквальных символов или ``None``, когда букв
        в тексте нет вообще.
    """
    letters = [
        char
        for char in text
        if char.isalpha() or _LATIN1_LOW <= ord(char) <= _LATIN1_HIGH
    ]
    if not letters:
        return None
    bad = [char for char in letters if _LATIN1_LOW <= ord(char) <= _LATIN1_HIGH]
    return len(bad) / len(letters)


def cyrillic_share(text: str) -> float | None:
    """Доля кириллических букв среди всех букв ``text``; ``None``, если букв нет."""
    letters = [char for char in text if char.isalpha()]
    if not letters:
        return None
    cyrillic = sum(1 for char in letters if "а" <= char.lower() <= "я" or char in "ёЁ")
    return cyrillic / len(letters)


def _is_broken_text(text: str, length: int) -> bool:
    """Страница с текстом, но без читаемой кириллицы (и это не кракозябры cp1251).

    Кракозябры cp1251 чинит перекодировка (``needs_encoding_fix``), поэтому
    такие страницы сюда не попадают. Страница без единой буквы при длине
    от :data:`SCAN_PAGE_MIN` тоже считается испорченной.
    """
    if length < SCAN_PAGE_MIN:
        return False
    ratio = mojibake_ratio(text)
    if ratio is not None and ratio > MOJIBAKE_THRESHOLD:
        return False
    share = cyrillic_share(text)
    return share is None or share < CYRILLIC_MIN


@dataclass
class PdfFeatures:
    """Признаки разбора одного PDF-файла.

    Attributes:
        pages: Число страниц.
        has_text_layer: Есть ли у файла текстовый слой (а не только картинки).
        scan_pages: Номера страниц-сканов, начиная с 1.
        mojibake_ratio: Доля кракозябр во всём тексте; ``None`` если текста нет.
        needs_encoding_fix: Нужна ли починка кодировки текста.
        head: Текст первых двух страниц, обрезанный до :data:`HEAD_LIMIT`.
        broken_text_pages: Номера страниц (с 1), где текст есть, но без
            кириллицы (см. :data:`CYRILLIC_MIN`) — им нужен OCR, как сканам.
        table_pages: Номера страниц (с 1), в тексте которых есть слова шапки спецификации.
    """

    pages: int
    has_text_layer: bool
    scan_pages: list[int] = field(default_factory=list)
    mojibake_ratio: float | None = None
    needs_encoding_fix: bool = False
    head: str = ""
    broken_text_pages: list[int] = field(default_factory=list)
    table_pages: list[int] = field(default_factory=list)


def analyze_pdf(path: Path) -> PdfFeatures:
    """Собрать :class:`PdfFeatures` для PDF-файла ``path``.

    Args:
        path: Путь к файлу PDF.

    Returns:
        Признаки файла: число страниц, наличие текстового слоя, страницы-сканы,
        доля кракозябр и начало текста.

    Raises:
        OSError, FileNotFoundError: Файл не читается.
        pdfplumber.PDFSyntaxError: Файл не является корректным PDF.
    """
    texts: list[str] = []
    table_pages: list[int] = []
    with pdfplumber.open(path) as pdf:
        for number, page in enumerate(pdf.pages, start=1):
            text = page.extract_text() or ""
            if _is_broken_text(text, sum(not char.isspace() for char in text)):
                words = repaired_words(path, number)
                text = " ".join(word.text for word in words) if words else text
            texts.append(text)
            if page_may_have_spec(page, texts[-1]):
                table_pages.append(number)

    lengths = [sum(1 for char in text if not char.isspace()) for text in texts]
    pages = len(texts)
    scan_pages = [
        number for number, length in enumerate(lengths, start=1) if length < SCAN_PAGE_MIN
    ]
    has_text_layer = bool(pages) and (sum(lengths) / pages) >= TEXT_LAYER_AVG

    ratio = mojibake_ratio("\n".join(texts))
    head = "\n".join(texts[:2])[:HEAD_LIMIT]
    broken = [
        number
        for number, (text, length) in enumerate(zip(texts, lengths), start=1)
        if _is_broken_text(text, length)
    ]
    return PdfFeatures(
        pages=pages,
        has_text_layer=has_text_layer,
        scan_pages=scan_pages,
        mojibake_ratio=ratio,
        needs_encoding_fix=ratio is not None and ratio > MOJIBAKE_THRESHOLD,
        head=head,
        broken_text_pages=broken,
        table_pages=table_pages,
    )
