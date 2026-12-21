"""Тесты разметки страницы: модели, починка кракозябры и разбивка на строки."""

from __future__ import annotations

import pytest

from tender.pdf.layout import PageLayout, Rule, Word, fix_mojibake, group_lines, layout_text


def _word(text: str, x0: float, top: float, size: float | None = None) -> Word:
    """Слово шириной 10 пунктов с нижней границей на 2 пункта ниже ``top``."""
    return Word(text=text, x0=x0, x1=x0 + 10.0, top=top, bottom=top + 2.0, size=size)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("длиíой шириíой", "длиной шириной"),
        ("Ëîòîê Ë 20.5", "Лоток Л 20.5"),
        ("×ÅÐÒÅÆ", "ЧЕРТЕЖ"),
        ("¨ìêîñòü 5 ë", "Ёмкость 5 л"),
        ("ÂÂÃíã(À)-LS 3×2,5", "ВВГнг(А)-LS 3×2,5"),
    ],
)
def test_fix_mojibake_repairs(source: str, expected: str) -> None:
    assert fix_mojibake(source) == expected


@pytest.mark.parametrize(
    "text",
    [
        "4×1,5 мм²",
        "20°С ±5",
        "Café",
        "Ø 3 мм",
        "Кабель ВВГнг(А)-LS 3х2,5",
        "Cable type 3x2.5 mm2",
    ],
)
def test_fix_mojibake_keeps_plain_text(text: str) -> None:
    assert fix_mojibake(text) == text


def test_fix_mojibake_repairs_single_letters_anywhere_in_line() -> None:
    """Одиночная подозрительная буква чинится независимо от порядка в строке."""
    assert fix_mojibake("Ë Ëîòîê") == "Л Лоток"
    assert fix_mojibake("Ëîòîê Ë") == "Лоток Л"


def test_fix_mojibake_keeps_symbol_next_to_digit() -> None:
    """«×» после последовательности и перед цифрой — часть числа, а не «Ч»."""
    assert fix_mojibake("ÅÐÒ×5") == "ЕРТ×5"
    assert fix_mojibake("5×ÅÐÒ") == "5×ЕРТ"


def test_fix_mojibake_keeps_length() -> None:
    source = "Ëîòîê ×ÅÐÒÅÆ ¨ìêîñòü 5 ë"
    assert len(fix_mojibake(source)) == len(source)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("у÷асток", "участок"),
        ("выклю÷атель", "выключатель"),
        ("а×б", "аЧб"),
        ("а¨б", "аЁб"),
        ("а¸б", "аёб"),
    ],
)
def test_fix_mojibake_fixes_symbols_between_cyrillic(source: str, expected: str) -> None:
    """Символ строго между двумя кириллическими буквами перечитывается как cp1251."""
    assert fix_mojibake(source) == expected


@pytest.mark.parametrize(
    "text",
    [
        "4×1,5",
        "3÷5",
        "Café",
        "20°С",
    ],
)
def test_fix_mojibake_keeps_symbols_outside_cyrillic(text: str) -> None:
    """Символы рядом с цифрами, латиницей и пробелами остаются без изменений."""
    assert fix_mojibake(text) == text


@pytest.mark.parametrize("symbol", ["×", "÷", "¨", "¸"])
def test_fix_mojibake_fixes_each_symbol_between_cyrillic(symbol: str) -> None:
    """Каждый из четырёх символов чинится между кириллическими буквами."""
    fixed = fix_mojibake(f"а{symbol}б")
    assert len(fixed) == 3
    assert fixed[0] == "а" and fixed[2] == "б"
    assert fixed[1] != symbol


@pytest.mark.parametrize("symbol", ["×", "÷", "¨", "¸"])
def test_fix_mojibake_keeps_symbol_next_to_digit(symbol: str) -> None:
    """Цифра слева от символа: символ не кириллица, замена не выполняется."""
    assert fix_mojibake(f"5{symbol}а") == f"5{symbol}а"


@pytest.mark.parametrize("symbol", ["×", "÷", "¨", "¸"])
def test_fix_mojibake_keeps_symbol_next_to_latin(symbol: str) -> None:
    """Латинская буква слева от символа: замена не выполняется."""
    assert fix_mojibake(f"a{symbol}б") == f"a{symbol}б"


@pytest.mark.parametrize("symbol", ["×", "÷", "¨", "¸"])
def test_fix_mojibake_keeps_symbol_next_to_punctuation(symbol: str) -> None:
    """Знак препинания рядом с символом: замена не выполняется."""
    assert fix_mojibake(f"а,{symbol}б") == f"а,{symbol}б"


def test_group_lines_merges_jitter() -> None:
    words = [_word("а", 10.0, 100.0), _word("б", 30.0, 101.5), _word("в", 50.0, 99.0)]
    lines = group_lines(words, tol=2.0)
    assert [[word.text for word in line] for line in lines] == [["а", "б", "в"]]


def test_group_lines_splits_distant_words() -> None:
    words = [_word("а", 10.0, 100.0), _word("б", 10.0, 120.0)]
    lines = group_lines(words, tol=2.0)
    assert [[word.text for word in line] for line in lines] == [["а"], ["б"]]


def test_group_lines_sorts_top_to_bottom_and_left_to_right() -> None:
    words = [
        _word("в", 50.0, 100.0),
        _word("а", 10.0, 100.0),
        _word("д", 10.0, 140.0),
        _word("б", 30.0, 140.0),
    ]
    lines = group_lines(words, tol=2.0)
    assert [[word.text for word in line] for line in lines] == [["а", "в"], ["д", "б"]]


def test_group_lines_empty() -> None:
    assert group_lines([]) == []


def test_layout_text() -> None:
    words = [
        _word("Кабель", 10.0, 100.0),
        _word("ВВГ", 60.0, 100.5),
        _word("3х2,5", 10.0, 130.0),
    ]
    assert layout_text(words) == "Кабель ВВГ\n3х2,5"


def test_layout_text_empty() -> None:
    assert layout_text([]) == ""


def test_page_layout_defaults_are_not_shared() -> None:
    first = PageLayout(number=1, width=595.0, height=842.0)
    second = PageLayout(number=2, width=595.0, height=842.0)

    first.words.append(_word("а", 10.0, 10.0))
    first.h_rules.append(Rule(x0=0.0, x1=10.0, top=20.0, bottom=20.0))
    first.v_rules.append(Rule(x0=0.0, x1=0.0, top=0.0, bottom=30.0))
    first.stamp_words.append(_word("штамп", 10.0, 800.0))

    assert second.words == []
    assert second.h_rules == []
    assert second.v_rules == []
    assert second.stamp_words == []
    assert second.stamp_top is None
    assert second.sheet_code is None
    assert second.sheet_title is None
    assert second.ocr is False
