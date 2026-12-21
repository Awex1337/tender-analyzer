"""Тесты отсечения штампа: слова задаются вручную, файлы не нужны."""

from __future__ import annotations

import pytest

from tender.pdf.clean import StampInfo, compact, split_stamp
from tender.pdf.layout import Word

# Заголовки ячеек штампа в разных написаниях: все должны распознаваться.
_STAMP_HEADERS = (
    ("Изм.", "Кол.уч.", "Лист", "№ док.", "Подп.", "Дата"),
    ("Изм.", "Кол. уч", "Лист", "Н.контр.", "Разраб.", "Дата"),
    ("Изм.", "Кол.уч.", "Лист", "N докум.", "Провер.", "Дата"),
    ("Изм.", "Кол.уч.", "Лист", "Подп.", "Дата", "Утв."),
)

# Шифр листа: подходящие и неподходящие токены.
_CODES = ("АБ-12-ЭМ.1", "1234.5-ЭС-01")
_NOT_CODES = ("21.110-2013", "Изм.1", "ГОСТ")


def _word(text: str, x0: float, top: float, size: float | None = None) -> Word:
    """Слово шириной в длину текста пунктов на высоте ``top``."""
    return Word(text=text, x0=x0, x1=x0 + 6.0 * len(text), top=top, bottom=top + 10.0, size=size)


def _row(texts: list[str], top: float, size: float | None = None) -> list[Word]:
    """Строка слов, идущая слева направо с шагом в десять пунктов."""
    return [_word(text, index * 10.0, top, size) for index, text in enumerate(texts)]


def _stamp_words(headers: list[str], top: float = 500.0) -> list[Word]:
    """Слова заголовка штампа: правее ``x0 = 300``."""
    return [_word(text, 300.0 + index * 40.0, top) for index, text in enumerate(headers)]


def test_compact_keeps_letters_and_digits() -> None:
    """Компактная форма оставляет только буквы и цифры в нижнем регистре."""
    assert compact("Кол. уч") == "колуч"
    # «№» — не буква, поэтому compact() его отбрасывает: остаётся «док».
    assert compact("№ док.") == "док"
    assert compact("N докум.") == "nдокум"
    assert compact("АБ-12") == "аб12"


@pytest.mark.parametrize("headers", _STAMP_HEADERS)
def test_stamp_headers_detected(headers: list[str]) -> None:
    """Разные написания ячеек заголовка штампа распознаются."""
    info = split_stamp(_stamp_words(headers))

    assert info.stamp_top == 500.0
    assert info.stamp_words == _stamp_words(headers)
    assert info.content_words == []


def test_words_above_stamp_stay_in_content() -> None:
    """Слова выше штампа и строка таблицы прямо над штампом остаются в содержимом."""
    words = [
        *_row(["Кабель", "силовой", "ВВгнг"], 100.0),
        *_row(["2", "125", "м"], 112.0),
        *_row(["Изм.", "Кол.уч.", "Лист", "№ док.", "Подп.", "Дата"], 500.0),
    ]

    info = split_stamp(words)

    assert info.stamp_top == 500.0
    assert info.content_words == words[:6]
    assert info.stamp_words == words[6:]


def test_document_word_is_not_a_stamp_header() -> None:
    """«Документация» не считается категорией номера документа, а «№ док.» считается."""
    words = [
        *_row(["Документация", "Лист", "Изм."], 500.0),
        *_row(["Изм.", "Кол.уч.", "Лист", "№ док.", "Подп.", "Дата"], 520.0),
    ]

    info = split_stamp(words)

    assert info.stamp_top == 520.0
    assert info.content_words == words[:3]
    assert info.stamp_words == words[3:]


def test_no_stamp_row_keeps_everything() -> None:
    """Без строки заголовков штампа все слова остаются содержимым."""
    words = [*_row(["Кабель", "силовой"], 100.0), _word("Лист", 300.0, 500.0)]

    info = split_stamp(words)

    assert info == StampInfo(content_words=words)
    assert info.stamp_top is None
    assert info.sheet_code is None
    assert info.sheet_title is None


@pytest.mark.parametrize("code", _CODES)
def test_sheet_code_found(code: str) -> None:
    """Шифр листа в области штампа найден."""
    words = [
        *_row(["Изм.", "Кол.уч.", "Лист", "№ док.", "Подп.", "Дата"], 500.0),
        _word(code, 300.0, 520.0),
    ]

    assert split_stamp(words).sheet_code == code


@pytest.mark.parametrize("token", _NOT_CODES)
def test_sheet_code_rejected(token: str) -> None:
    """Токены без букв, без цифр или без дефиса шифром не считаются."""
    words = [
        *_row(["Изм.", "Кол.уч.", "Лист", "№ док.", "Подп.", "Дата"], 500.0),
        _word(token, 300.0, 520.0),
    ]

    assert split_stamp(words).sheet_code is None


def test_longest_code_wins() -> None:
    """Из подходящих токенов выбирается самый длинный."""
    words = [
        *_row(["Изм.", "Кол.уч.", "Лист", "№ док.", "Подп.", "Дата"], 500.0),
        _word("АБ-12-ЭМ.1", 300.0, 520.0),
        _word("АБ-12-ЭМ.1.2", 400.0, 520.0),
    ]

    assert split_stamp(words).sheet_code == "АБ-12-ЭМ.1.2"


def test_sheet_title_picked_by_size() -> None:
    """Название листа — строка с наибольшим средним размером шрифта."""
    words = [
        *_row(["Изм.", "Кол.уч.", "Лист", "№ док.", "Подп.", "Дата"], 500.0),
        *_row(["Щит", "управления", "освещения"], 520.0, size=8.0),
        *_row(["Щит", "учетный"], 540.0, size=14.0),
    ]

    assert split_stamp(words).sheet_title == "Щит учетный"


def test_sheet_title_tie_prefers_longer_line() -> None:
    """При равном размере шрифта выбирается более длинная строка."""
    words = [
        *_row(["Изм.", "Кол.уч.", "Лист", "№ док.", "Подп.", "Дата"], 500.0),
        *_row(["Щит", "учетный"], 520.0, size=12.0),
        *_row(["Щит", "учета", "электрической", "энергии"], 540.0, size=12.0),
    ]

    assert split_stamp(words).sheet_title == "Щит учета электрической энергии"


@pytest.mark.parametrize(
    "headers",
    (
        ["Изм.", "Кол.", "уч", "Лист", "№", "док.", "Подп.", "Дата"],
        ["Изм.", "Кол.", "уч", "Лист", "N", "докум.", "Провер.", "Дата"],
        ["Изм.", "Кол.", "уч", "Лист", "Н.", "контр.", "Разраб.", "Дата"],
    ),
)
def test_split_headers_detected(headers: list[str]) -> None:
    """Заголовок штампа, разбитый на отдельные слова, распознаётся целиком."""
    words = _row(headers, 500.0)

    info = split_stamp(words)

    assert info.stamp_top == 500.0
    assert info.stamp_words == words
    assert info.content_words == []


def test_split_pair_sets_left_border() -> None:
    """Левая граница штампа — по левому слову пары «Кол.» + «уч»."""
    words = [
        *_row(["Изм.", "Кол.", "уч", "Лист", "№", "док.", "Подп.", "Дата"], 500.0),
        _word("АБ-12-ЭМ.1", 300.0, 520.0),
    ]

    info = split_stamp(words)

    assert info.stamp_top == 500.0
    assert info.stamp_words == words
    assert info.sheet_code == "АБ-12-ЭМ.1"


def test_lowest_stamp_row_used() -> None:
    """Из двух строк с категориями берётся самая нижняя."""
    words = [
        *_row(["Изм.", "Кол.уч.", "Лист"], 480.0),
        *_row(["Изм.", "Кол.уч.", "Лист", "№ док.", "Подп.", "Дата"], 500.0),
    ]

    info = split_stamp(words)

    assert info.stamp_top == 500.0
    assert info.content_words == words[:3]
    assert info.stamp_words == words[3:]


def test_sheet_code_above_stamp_row_and_title_inside() -> None:
    """Шифр в верхней графе штампа (выше строки «Изм. Кол.уч…») находится,
    а строка спецификации над штампом не становится названием листа."""
    words = (
        [
            _word("Лоток", 300.0, 420.0, size=14.0),
            _word("кабельный", 340.0, 420.0, size=14.0),
            _word("перфорированный", 400.0, 420.0, size=14.0),
        ]
        + [_word("АБ-12-ЭМ.1", 300.0, 460.0, size=12.0)]
        + _stamp_words(["Изм.", "Кол.уч.", "Лист", "№ док.", "Подп.", "Дата"], top=500.0)
        + [
            _word("План", 300.0, 520.0, size=11.0),
            _word("кабельных", 330.0, 520.0, size=11.0),
            _word("трасс", 390.0, 520.0, size=11.0),
        ]
    )

    info = split_stamp(words)

    assert info.sheet_code == "АБ-12-ЭМ.1"
    assert info.sheet_title == "План кабельных трасс"
