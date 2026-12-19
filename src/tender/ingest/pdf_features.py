"""Признаки PDF-файла пакета тендера: текстовый слой, сканы и кракозябры.

Модуль только читает PDF и возвращает признаки; исключения ``pdfplumber`` не
проглатываются — их обрабатывает вызывающий код (см. :mod:`tender.ingest`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pdfplumber

__all__ = [
    "HEAD_LIMIT",
    "MOJIBAKE_THRESHOLD",
    "SCAN_PAGE_MIN",
    "TEXT_LAYER_AVG",
    "PdfFeatures",
    "analyze_pdf",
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
    """

    pages: int
    has_text_layer: bool
    scan_pages: list[int] = field(default_factory=list)
    mojibake_ratio: float | None = None
    needs_encoding_fix: bool = False
    head: str = ""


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
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            texts.append(page.extract_text() or "")

    lengths = [sum(1 for char in text if not char.isspace()) for text in texts]
    pages = len(texts)
    scan_pages = [
        number for number, length in enumerate(lengths, start=1) if length < SCAN_PAGE_MIN
    ]
    has_text_layer = bool(pages) and (sum(lengths) / pages) >= TEXT_LAYER_AVG

    ratio = mojibake_ratio("\n".join(texts))
    head = "\n".join(texts[:2])[:HEAD_LIMIT]

    return PdfFeatures(
        pages=pages,
        has_text_layer=has_text_layer,
        scan_pages=scan_pages,
        mojibake_ratio=ratio,
        needs_encoding_fix=ratio is not None and ratio > MOJIBAKE_THRESHOLD,
        head=head,
    )
