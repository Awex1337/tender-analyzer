import pytest

from tender.normalize import norm_text, norm_unit, numeric_tokens, split_name_mark


def test_norm_text_merges_latin_and_cyrillic_homoglyphs() -> None:
    assert norm_text("ВВГнг(A)-LS") == norm_text("ВВГнг(А)-LS")


def test_norm_text_keeps_pure_latin_tokens_intact() -> None:
    assert "nsx250b" in norm_text("NSX250B")


@pytest.mark.parametrize("raw", ["4x1,5", "4×1,5", "4х1,5", "4 x 1,5"])
def test_norm_text_normalizes_multiplication_sign(raw: str) -> None:
    assert norm_text(raw) == "4х1,5"


def test_norm_text_replaces_yo_and_collapses_whitespace() -> None:
    assert norm_text("Ёлка\tЁЛКА") == "елка елка"
    assert norm_text('Кабель\t"Масса"\t 100  кг') == "кабель масса 100 кг"


def test_numeric_tokens_returns_only_tokens_with_digits() -> None:
    assert numeric_tokens("КВВГЭнг(А)-LS 4х1,5") == {"4х1,5"}


def test_numeric_tokens_strips_trailing_punctuation() -> None:
    assert numeric_tokens("ШО-220/II УХЛ1.") == {"шо-220/ii", "ухл1"}


def test_numeric_tokens_drops_tokens_without_digits() -> None:
    assert numeric_tokens("кабель провод") == set()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("шт", "шт"),
        ("Шт", "шт"),
        ("шт.", "шт"),
        ("штук", "шт"),
        ("м", "м"),
        ("м.", "м"),
        ("п.м.", "м"),
        ("м.п.", "м"),
        ("пог.м", "м"),
        ("кг", "кг"),
        ("Кг", "кг"),
        ("кг.", "кг"),
        ("т", "т"),
        ("тн", "т"),
        ("тонн", "т"),
        ("м2", "м2"),
        ("м кв.", "м2"),
        ("кв.м", "м2"),
        ("м²", "м2"),
        ("м3", "м3"),
        ("м куб.", "м3"),
        ("м.куб", "м3"),
        ("куб.м", "м3"),
        ("м³", "м3"),
        ("к-т", "компл"),
        ("компл.", "компл"),
        ("комплект", "компл"),
        ("Л", "л"),
        ("л", "л"),
        ("118 шт. на стеллажах", "шт"),
    ],
)
def test_norm_unit_canonicals(raw: str, expected: str) -> None:
    assert norm_unit(raw) == expected


@pytest.mark.parametrize("raw", [None, "", "   "])
def test_norm_unit_empty_returns_none(raw: str | None) -> None:
    assert norm_unit(raw) is None


def test_norm_unit_unknown_value_is_only_normalized() -> None:
    assert norm_unit("упак") == "упак"


def test_split_name_mark_splits_on_tab() -> None:
    assert split_name_mark("Кабель\tКВВГЭнг 4х1,5") == ("Кабель", "КВВГЭнг 4х1,5")


def test_split_name_mark_without_tab_returns_none_mark() -> None:
    assert split_name_mark("Кабель") == ("Кабель", None)


def test_split_name_mark_collapses_extra_tabs() -> None:
    assert split_name_mark("Кабель\t\tМарка") == ("Кабель", "Марка")


def test_split_name_mark_empty_mark_returns_none() -> None:
    assert split_name_mark("Кабель\t  ") == ("Кабель", None)


def test_split_name_mark_replaces_newlines_in_name() -> None:
    assert split_name_mark("Кабель\nВВГнг\tМарка") == ("Кабель ВВГнг", "Марка")


def test_split_name_mark_keeps_quotes() -> None:
    assert split_name_mark('Щит "ЩО-70"\tМарка "X"') == ('Щит "ЩО-70"', 'Марка "X"')
