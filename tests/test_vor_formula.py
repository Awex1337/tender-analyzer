"""Тесты разбора свободной строки перечня (:mod:`tender.extract.vor_formula`)."""

from __future__ import annotations

from tender.extract.vor_formula import FormulaResult, fix_unit, parse_formula
from tender.normalize import norm_unit


def test_two_cables_split_by_comma() -> None:
    """Две позиции через запятую: марки «4x1,5» и «7x1,5» не обрезаются."""
    result = parse_formula(
        "Кабель контрольный КВВГЭнг-LS 4x1,5 - 6560 м.п., "
        "Кабель контрольный КВВГЭнг-LS 7x1,5 - 120 м.п."
    )

    assert len(result.items) == 2
    assert [item.quantity for item in result.items] == [6560.0, 120.0]
    assert all(item.unit == norm_unit("м") for item in result.items)
    assert "4x1,5" in result.items[0].name
    assert "7x1,5" in result.items[1].name


def test_prefix_before_colon_is_prepended() -> None:
    """Префикс до двоеточия становится частью наименования."""
    result = parse_formula(
        "Выключатели автоматические: «Legrand» серии DX-Standart 2Р 6А - 8 шт."
    )

    assert len(result.items) == 1
    item = result.items[0]
    assert item.name == "Выключатели автоматические «Legrand» серии DX-Standart 2Р 6А"
    assert item.quantity == 8.0
    assert item.unit == norm_unit("шт")


def test_comma_inside_mark_is_kept() -> None:
    """Запятая внутри марки не рвёт позицию."""
    result = parse_formula("Клемма проходная WDU 2,5 - 455 шт.")

    assert len(result.items) == 1
    assert result.items[0].name == "Клемма проходная WDU 2,5"
    assert result.items[0].quantity == 455.0


def test_according_becomes_note() -> None:
    """Ссылка «согласно <код>» уходит в ``note`` и убирается из наименования."""
    result = parse_formula("Шкаф ШЭ, согласно 0070.0-ПВМ-ИОС1.2-Т4-ОЛ1 - 4 шт")

    assert len(result.items) == 1
    item = result.items[0]
    assert item.name == "Шкаф ШЭ"
    assert item.note is not None
    assert "0070.0-ПВМ-ИОС1.2-Т4-ОЛ1" in item.note
    assert item.quantity == 4.0


def test_quantity_without_dash() -> None:
    """Количество, отделённое только пробелом, тоже распознаётся."""
    result = parse_formula("Кабель силовой с медными жилами ВВГнг(A)-LS 3х4-660 1324 п.м.")

    assert len(result.items) == 1
    item = result.items[0]
    assert item.quantity == 1324.0
    assert item.unit == norm_unit("м")
    assert item.name.endswith("3х4-660")


def test_v_equals_quantity() -> None:
    """Запись «V = 158.16 м3» разбирается, запятые в наименовании сохраняются."""
    result = parse_formula("Щебень М 1000, фракция 40-80(70) мм, группа 2 V = 158.16 м3")

    assert len(result.items) == 1
    item = result.items[0]
    assert item.quantity == 158.16
    assert item.unit == norm_unit("м3")
    assert item.name.startswith("Щебень М 1000, фракция")


def test_tonnage_unit() -> None:
    """«тн» приводится к канонической «т»."""
    result = parse_formula("Провод неизолированный для воздушных линий АС 400/51 - 1,34 тн.")

    assert len(result.items) == 1
    item = result.items[0]
    assert item.quantity == 1.34
    assert item.unit == norm_unit("т")


def test_dot_after_unit_does_not_split() -> None:
    """Точка сразу после единицы («м3.,») не считается границей позиций."""
    result = parse_formula("Лотки железобетонные - 45,92 м3., Плиты перекрытия ПТ - 3,2 м3")

    assert len(result.items) == 2
    assert [item.quantity for item in result.items] == [45.92, 3.2]


def test_dot_before_capital_splits() -> None:
    """Точка, за которой начинается строка с заглавной буквы, делит позиции."""
    result = parse_formula("Кабель ВВГ 3х2,5 - 10 м. Кабель ВВГ 3х4 - 20 м")

    assert len(result.items) == 2
    assert [item.quantity for item in result.items] == [10.0, 20.0]


def test_digits_only_line_is_empty() -> None:
    """Строка из одних цифр и пробелов даёт пустой результат без остатков."""
    result = parse_formula("1 2 3 4 5 6")

    assert result == FormulaResult()
    assert result.items == []
    assert result.leftovers == []


def test_text_without_quantity_goes_to_leftovers() -> None:
    """Строка без количества целиком уходит в ``leftovers``."""
    result = parse_formula("Материалы по месту")

    assert result.items == []
    assert result.leftovers == ["Материалы по месту"]


def test_mixed_line_keeps_leftover() -> None:
    """Позиция находится, а хвост без количества остаётся в ``leftovers``."""
    result = parse_formula("Кабель ВВГ 3х2,5 - 10 м, прочие материалы по месту")

    assert len(result.items) == 1
    assert result.items[0].quantity == 10.0
    assert result.leftovers == ["прочие материалы по месту"]


def test_quantity_with_non_breaking_space() -> None:
    """Неразрывный пробел внутри количества не мешает разбору."""
    result = parse_formula("Кабель - 1\xa0000 м")

    assert len(result.items) == 1
    assert result.items[0].quantity == 1000.0
    assert result.items[0].unit == norm_unit("м")


def test_incl_does_not_eat_next_word() -> None:
    """Оговорка «в т.ч.» вырезается, но следующее слово остаётся в наименовании."""
    result = parse_formula("Кабель в т.ч. медный - 100 м")

    assert len(result.items) == 1
    assert result.items[0].name == "Кабель медный"
    assert result.items[0].quantity == 100.0


def test_leftover_is_stripped_of_line_break() -> None:
    """Перевод строки из ячейки не попадает в ``leftovers``."""
    result = parse_formula("Материалы по месту\n")

    assert result.items == []
    assert result.leftovers == ["Материалы по месту"]


def test_raw_is_the_cleaned_element() -> None:
    """``raw`` хранит очищенный элемент: без ведущих пробела и запятой."""
    result = parse_formula(
        "Кабель контрольный КВВГЭнг-LS 4x1,5 - 6560 м.п., "
        "Кабель контрольный КВВГЭнг-LS 7x1,5 - 120 м.п."
    )

    assert len(result.items) == 2
    raw = result.items[1].raw
    assert raw == raw.strip()
    assert not raw.startswith((" ", ",", "\t", "\n", "\xa0"))


def test_lowercase_continuation_is_joined() -> None:
    """Характеристика со строчной буквы присоединяется к предыдущей позиции."""
    result = parse_formula(
        "Лежни железобетонные ЛЖ-1,6, бетон B15, объем 0,17 м3, "
        "расход арматуры 44,1 кг - 8 шт"
    )

    assert len(result.items) == 1
    item = result.items[0]
    assert item.name.startswith("Лежни железобетонные ЛЖ-1,6")
    assert item.quantity == 8.0
    assert item.unit == norm_unit("шт")
    assert result.leftovers == []


def test_lowercase_continuation_without_quantity_stays_separate() -> None:
    """Кусок со строчной буквы без количества не присоединяется."""
    result = parse_formula("Кабель ВВГ 3х2,5 - 10 м, прочие материалы по месту")

    assert len(result.items) == 1
    assert result.items[0].quantity == 10.0
    assert result.leftovers == ["прочие материалы по месту"]


def test_lowercase_continuation_after_dash_stays_separate() -> None:
    """Позиция с количеством через тире не поглощает следующий кусок."""
    result = parse_formula("кабель ВВГ - 10 м, провод ПуГВ - 5 м")

    assert len(result.items) == 2
    assert [item.quantity for item in result.items] == [10.0, 5.0]


def test_generic_prefix_is_not_duplicated() -> None:
    """Обобщающее слово префикса не добавляется, если оно уже есть в наименовании."""
    result = parse_formula("Реле промежуточные: РП-18 - 6 шт., Реле указательное РУ21/1 - 36 шт.")

    assert len(result.items) == 2
    assert [item.name for item in result.items] == [
        "Реле промежуточные РП-18",
        "Реле указательное РУ21/1",
    ]


def test_generic_prefix_is_added_when_name_differs() -> None:
    """Префикс добавляется, когда наименование его не дублирует."""
    result = parse_formula("Кабель: ВВГ 3х2,5 - 10 м")

    assert len(result.items) == 1
    assert result.items[0].name == "Кабель ВВГ 3х2,5"


def test_fix_unit() -> None:
    """Приведение написаний единиц измерения к канонической форме."""
    assert fix_unit("м.п.") == norm_unit("м")
    assert fix_unit("т.н.") == norm_unit("т")
    assert fix_unit(None) is None
