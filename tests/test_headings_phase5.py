"""Тесты фазы 5: отсечение названий организаций в штампе и заголовки опросного листа."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from tender.extract.questionnaire import extract, parse_heading, stamp_fallback_name
from tender.pdf.clean import _title_candidate, split_stamp
from tender.pdf.layout import Word


# ── clean.py: _title_candidate отклоняет организации ──────────────────────


def _word(text: str, x0: float = 0, x1: float = 100, top: float = 0, bottom: float = 12, size: float = 12.0) -> Word:
    return Word(text=text, x0=x0, x1=x1, top=top, bottom=bottom, size=size)


def test_title_candidate_rejects_ooo() -> None:
    """«ООО «Альфа»» не проходит как название листа."""
    line = [_word("ООО"), _word("«Альфа»")]
    assert _title_candidate(line) is None


def test_title_candidate_rejects_ao() -> None:
    """«АО» отклоняется."""
    line = [_word("АО"), _word("«Ромашка»", size=14)]
    assert _title_candidate(line) is None


def test_title_candidate_rejects_obshchestvo() -> None:
    """«Общество с ограниченной ответственностью» отклоняется."""
    line = [_word("Общество"), _word("с"), _word("ограниченной"), _word("ответственностью", size=14)]
    assert _title_candidate(line) is None


def test_title_candidate_rejects_kopiroval() -> None:
    """«Копировал» отклоняется."""
    line = [_word("Копировал"), _word("Иванов", size=14)]
    assert _title_candidate(line) is None


def test_title_candidate_accepts_normal_title() -> None:
    """Обычное название проходит."""
    line = [_word("План"), _word("кабельных"), _word("трасс", size=14)]
    result = _title_candidate(line)
    assert result is not None
    assert "План" in result[2]


def test_title_candidate_accepts_aopo() -> None:
    """«Щит АОПО» — АОПО не совпадает с шаблоном отсечения (не «АО» в одиночку)."""
    line = [_word("Щит"), _word("АОПО", size=14)]
    result = _title_candidate(line)
    assert result is not None


def test_ooo_larger_than_plan_title_is_rejected() -> None:
    """Если «ООО «Альфа»» крупнее «План кабельных трасс», название — «План кабельных трасс»."""
    words = [
        _word("ООО", x0=0, x1=50, top=0, bottom=14, size=16),
        _word("«Альфа»", x0=50, x1=120, top=0, bottom=14, size=16),
        _word("План", x0=0, x1=40, top=20, bottom=32, size=12),
        _word("кабельных", x0=40, x1=100, top=20, bottom=32, size=12),
        _word("трасс", x0=100, x1=160, top=20, bottom=32, size=12),
    ]
    info = split_stamp(words)
    # Без штампа split_stamp вернёт все слова как содержимое; проверим _best_title.
    from tender.pdf.clean import _best_title
    from tender.pdf.layout import group_lines
    lines = group_lines(words)
    title = _best_title(lines)
    assert title == "План кабельных трасс"


# ── questionnaire.py: parse_heading ────────────────────────────────────────


def test_parse_heading_zadanie_zavodu_izgotovitelyu() -> None:
    """«Задание заводу-изготовителю на шкаф ШЭ-1» -> «Шкаф ШЭ-1»."""
    assert parse_heading("Задание заводу-изготовителю на шкаф ШЭ-1") == "Шкаф ШЭ-1"


def test_parse_heading_zadanie_zavodu_izgotovityelyu_upper() -> None:
    """«ЗАДАНИЕ ЗАВОДУ – ИЗГОТОВИТЕЛЮ № 5 на изготовление шкафа ШУ-2» -> «Шкафа ШУ-2»."""
    assert parse_heading("ЗАДАНИЕ ЗАВОДУ – ИЗГОТОВИТЕЛЮ № 5 на изготовление шкафа ШУ-2") == "Шкафа ШУ-2"


def test_parse_heading_zadanie_zavodu_izgotovitelyu_no_name() -> None:
    """«Задание заводу изготовителю» — нет наименования, возвращает None."""
    assert parse_heading("Задание заводу изготовителю") is None


def test_parse_heading_zadanie_na_proektirovanie() -> None:
    """«Задание на проектирование» — не заголовок опросного листа, возвращает None."""
    assert parse_heading("Задание на проектирование") is None


def test_parse_heading_karta_zakaza() -> None:
    """Старый кейс: «Карта заказа на шкаф ШЭ-1» -> «Шкаф ШЭ-1»."""
    assert parse_heading("Карта заказа на шкаф ШЭ-1") == "Шкаф ШЭ-1"


def test_parse_heading_oprosny_list() -> None:
    """Старый кейс: «Опросный лист ЩУ-7» -> «ЩУ-7»."""
    assert parse_heading("Опросный лист ЩУ-7") == "ЩУ-7"


# ── questionnaire.py: stamp_fallback_name ──────────────────────────────────


def test_stamp_fallback_finds_code() -> None:
    """Штамп «Н. контр. Петров 01.02.24 Карта заказа ЩУ-7» даёт «ЩУ-7»."""
    stamp_words = [
        _word("Н.", x0=0, x1=20, top=0, bottom=10),
        _word("контр.", x0=20, x1=60, top=0, bottom=10),
        _word("Петров", x0=60, x1=100, top=0, bottom=10),
        _word("01.02.24", x0=100, x1=150, top=0, bottom=10),
        _word("Карта", x0=150, x1=190, top=0, bottom=10),
        _word("заказа", x0=190, x1=230, top=0, bottom=10),
        _word("ЩУ-7", x0=230, x1=270, top=0, bottom=10),
    ]
    page = MagicMock()
    page.layout = MagicMock()
    page.layout.stamp_words = stamp_words
    assert stamp_fallback_name(page) == "ЩУ-7"


def test_stamp_fallback_no_match() -> None:
    """Штамп без «карта заказа» — None."""
    stamp_words = [_word("Лист", x0=0, x1=30, top=0, bottom=10)]
    page = MagicMock()
    page.layout = MagicMock()
    page.layout.stamp_words = stamp_words
    assert stamp_fallback_name(page) is None


def test_stamp_fallback_none_layout() -> None:
    """layout=None — None."""
    page = MagicMock()
    page.layout = None
    assert stamp_fallback_name(page) is None


def test_extract_stamp_fallback_no_warning() -> None:
    """Fallback по штампу находит позицию и не добавляет предупреждение «не найдено»."""
    from tender.extract.questionnaire import extract

    stamp_words = [
        _word("Н.", x0=0, x1=20, top=0, bottom=10),
        _word("контр.", x0=20, x1=60, top=0, bottom=10),
        _word("Петров", x0=60, x1=100, top=0, bottom=10),
        _word("01.02.24", x0=100, x1=150, top=0, bottom=10),
        _word("Карта", x0=150, x1=190, top=0, bottom=10),
        _word("заказа", x0=190, x1=230, top=0, bottom=10),
        _word("ЩУ-7", x0=230, x1=270, top=0, bottom=10),
    ]

    layout = MagicMock()
    layout.stamp_words = stamp_words
    layout.sheet_code = None
    layout.sheet_title = None
    layout.words = [_word("Какой-то текст", x0=0, x1=200, top=50, bottom=60)]

    page = MagicMock()
    page.number = 1
    page.ocr = False
    page.layout = layout

    doc = MagicMock()
    doc.path = "test.pdf"
    doc.pages = 1
    doc.spec_pages = []

    # Мок для iter_pages
    import tender.extract.questionnaire as mod
    original_iter_pages = mod.iter_pages
    mod.iter_pages = lambda doc, path, ocr, warnings, stats: iter([page])

    try:
        result = extract(doc, Path("test.pdf"))
        assert len(result.positions) == 1
        assert result.positions[0].name == "ЩУ-7"
        assert result.positions[0].quantity is None
        assert not any("не найдено ни наименование, ни таблица" in w for w in result.warnings)
    finally:
        mod.iter_pages = original_iter_pages
