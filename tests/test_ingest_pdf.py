"""Тесты признаков PDF: сканы, текстовый слой, кракозябры и ``head``."""

from __future__ import annotations

from pathlib import Path

from ingest_helpers import make_pdf
from tender.ingest.pdf_features import (
    MOJIBAKE_THRESHOLD,
    PdfFeatures,
    analyze_pdf,
    mojibake_ratio,
)

# Слово «Обозначение», прочитанное как cp1251 и записанное latin-1.
_MOJIBAKE = "Îáîçíà÷åíèå "


def test_mojibake_ratio_of_plain_text_is_zero() -> None:
    assert mojibake_ratio("abc") == 0.0


def test_mojibake_ratio_without_letters_is_none() -> None:
    assert mojibake_ratio("") is None


def test_mojibake_ratio_counts_latin1_letters() -> None:
    assert mojibake_ratio("ÎÎab") == 0.5


def test_image_page_is_detected_as_scan(tmp_path: Path) -> None:
    features = analyze_pdf(make_pdf(tmp_path / "mixed.pdf", ["A" * 200, None]))

    assert features.pages == 2
    assert features.scan_pages == [2]
    # Среднее (200 + 0) / 2 = 100 символов на страницу — текстовый слой есть.
    assert features.has_text_layer is True


def test_short_text_page_still_counts_as_text(tmp_path: Path) -> None:
    features = analyze_pdf(make_pdf(tmp_path / "short.pdf", ["B" * 60, None]))

    # Среднее (60 + 0) / 2 = 30 символов на страницу — текстового слоя нет.
    assert features.has_text_layer is False
    assert features.scan_pages == [2]


def test_mojibake_text_needs_encoding_fix(tmp_path: Path) -> None:
    features = analyze_pdf(make_pdf(tmp_path / "mojibake.pdf", [_MOJIBAKE * 10]))

    assert features.needs_encoding_fix is True
    assert features.mojibake_ratio is not None
    assert features.mojibake_ratio > 0.5


def test_clean_text_does_not_need_encoding_fix(tmp_path: Path) -> None:
    features = analyze_pdf(
        make_pdf(tmp_path / "clean.pdf", ["Normal english specification text " * 5])
    )

    assert features.needs_encoding_fix is False
    assert features.mojibake_ratio == 0.0


def test_head_contains_only_first_two_pages(tmp_path: Path) -> None:
    features = analyze_pdf(
        make_pdf(
            tmp_path / "three.pdf",
            ["P1 first page marker", "P2 second page marker", "P3 third page marker"],
        )
    )

    assert "P1 first page marker" in features.head
    assert "P2 second page marker" in features.head
    assert "P3 third page marker" not in features.head


def test_features_defaults_are_empty() -> None:
    features = PdfFeatures(pages=0, has_text_layer=False)

    assert features.scan_pages == []
    assert features.mojibake_ratio is None
    assert features.needs_encoding_fix is False
    assert features.head == ""


def test_threshold_is_a_small_fraction() -> None:
    assert 0.0 < MOJIBAKE_THRESHOLD < 1.0


def test_cyrillic_share() -> None:
    from tender.ingest.pdf_features import cyrillic_share

    assert cyrillic_share("123 -- 456") is None
    assert cyrillic_share("Схема ИТС") == 1.0
    assert cyrillic_share("AC AC 10P") == 0.0
    assert cyrillic_share("Шк QF") == 0.5


def test_broken_text_pages(tmp_path: Path) -> None:
    """Текст без кириллицы (латиница от испорченного шрифта) — страница для OCR.

    Пустая страница — обычный скан, кракозябры cp1251 чинит перекодировка,
    поэтому ни та, ни другая в broken_text_pages не попадают.
    """
    path = make_pdf(
        tmp_path / "drawing.pdf",
        ["-110 - - 2 AC AC 750/1 10P TA9 750/1 10P " * 3, None, "Îáîçíà÷åíèå " * 10],
    )
    features = analyze_pdf(path)
    assert features.broken_text_pages == [1]
    assert features.scan_pages == [2]
