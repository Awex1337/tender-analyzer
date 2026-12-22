"""Тесты чистых функций сравнения позиций."""

from __future__ import annotations

from collections import Counter

import pytest

from tender.assemble.compare import (
    compare_text,
    first_noun,
    marks,
    mass_kg,
    numbers,
    quantities_agree,
    quantity_variants,
    same_item,
    similarity,
    sum_key,
)
from tender.schema import Position


def pos(
    name: str,
    mark: str | None = None,
    quantity: float | None = None,
    unit: str | None = None,
    characteristics: str | None = None,
) -> Position:
    """Собрать позицию с указанными полями."""
    return Position(
        name=name,
        mark=mark,
        quantity=quantity,
        unit=unit,
        characteristics=characteristics,
    )


@pytest.mark.parametrize(
    ("a", "b"),
    [
        (
            pos("Кабель контрольный КВВГнг(А)-LS 4х2,5", quantity=100, unit="м"),
            pos("Кабель КВВГнг-LS 4x2.5", quantity=300, unit="м"),
        ),
        (
            pos("Кабель силовой с медными жилами ВВГнг(А)-LS 5х16-660", quantity=750, unit="м"),
            pos(
                "Кабель, с медной жилой, изоляцией и оболочкой из ПВХ",
                mark="ВВГнг(А)-LS-5х16-1",
                quantity=760,
                unit="м",
            ),
        ),
        (
            pos("Опора шинная ОШ-110/II, 4500мм", quantity=12, unit="шт"),
            pos("Шинная опора (высота не менее 4500 мм)", mark="ОШ-110/II", quantity=12, unit="шт"),
        ),
        (
            pos("Сталь полосовая 50х4 мм", quantity=0.83, unit="т"),
            pos("Полоса стальная ГОСТ 103-2006", characteristics="50х4", quantity=832.1, unit="кг"),
        ),
        (
            pos("50х4 Сталь полосовая", quantity=530, unit="м", characteristics="Масса ед, кг: 1,57"),
            pos("Сталь полосовая", quantity=832.1, unit="кг"),
        ),
        (
            pos("Провод неизолированный для воздушных линий АС 240/32", quantity=1.34, unit="т"),
            pos("Провод сталеалюминиевый", mark="АС-240/32", quantity=900, unit="м"),
        ),
        (
            pos("Выключатель вакуумный", quantity=8, unit="компл"),
            pos("Вакуумные выключатели 35 кВ", quantity=8, unit="шт"),
        ),
        (
            pos("Рама опорная Р-1, горячий цинк", quantity=8, unit="компл"),
            pos("Рама опорная Р-1", quantity=8),
        ),
    ],
)
def test_same_item_matches(a: Position, b: Position) -> None:
    """Каждая пара из спецификации считается одним предметом."""
    assert same_item(a, b) is not None


@pytest.mark.parametrize(
    ("a", "b"),
    [
        (pos("ВВГнг 3х4", quantity=100, unit="м"), pos("ВВГнг 5х35", quantity=100, unit="м")),
        (
            pos("Опора шинная ОШ-110/II, 4500мм", quantity=12, unit="шт"),
            pos("Опора шинная ОШ-110/II, 2500мм", quantity=12, unit="шт"),
        ),
        (
            pos("Зажим аппаратный А2А-120-2", quantity=50, unit="шт"),
            pos("Зажим аппаратный А2А-120-3", quantity=50, unit="шт"),
        ),
        (
            pos("Вакуумные выключатели 35 кВ", quantity=3, unit="шт"),
            pos("Выключатель вакуумный", quantity=8, unit="компл"),
        ),
        (pos("Рама опорная Р-1", quantity=8), pos("Рама опорная Р-2", quantity=8)),
        (
            pos("Реле промежуточное РП-1", quantity=10, unit="шт"),
            pos("Реле указательное РУ-1", quantity=10, unit="шт"),
        ),
        (pos("Болт М12х60", quantity=100, unit="шт"), pos("Болт М16х60", quantity=100, unit="шт")),
        (
            pos("Болт М12х60", quantity=100, unit="шт"),
            pos("Шайба М12х60", quantity=100, unit="шт"),
        ),
    ],
)
def test_same_item_rejects(a: Position, b: Position) -> None:
    """Пары с другими размерами, марками или количеством не совпадают."""
    assert same_item(a, b) is None


def test_compare_text_keeps_suffixes_and_drops_standard() -> None:
    """Марка сохраняется целиком, стандарт и «(А)» убираются."""
    text = compare_text(pos("Полоса стальная ГОСТ 103-2006 50х4", mark="КП-А"))
    assert "гост" not in text
    assert "50х4" in text
    assert "нг" in compare_text(pos("Кабель КВВГнг(А)-LS 4х2,5"))


def test_compare_text_adds_characteristics_only_without_digits() -> None:
    """Характеристика добавляется, когда в имени и марке нет цифр."""
    with_digits = pos("Полоса 50х4", characteristics="сталь 09Г2С")
    assert "сталь" not in compare_text(with_digits)
    plain = pos("Полоса стальная", characteristics="сталь 09Г2С")
    assert "сталь 09г2с" in compare_text(plain)
    long_chars = pos("Полоса стальная", characteristics="длина " + "х" * 50)
    assert compare_text(long_chars) == "полоса стальная"


def test_sum_key_drops_separators() -> None:
    """Скобки, кавычки и разделители вне чисел становятся пробелами."""
    key = sum_key(pos('Кабель "ВВГнг(А)-LS" 4х2,5', quantity=100, unit="м"))
    assert key == "кабель ввгнг ls 4х2,5"


def test_numbers_splits_sizes_and_counts() -> None:
    """Размер отделяется от одиночных чисел, напряжение и разрядность отбрасываются."""
    sizes, counts = numbers(compare_text(pos("Кабель ВВГнг(А)-LS 5х16-660 0,38 кВ", quantity=1, unit="м")))
    assert sizes == {"5х16"}
    assert counts == Counter({"0,38"})

    sizes, counts = numbers(compare_text(pos("Труба стальная 100 мм", quantity=1, unit="м")))
    assert sizes == set()
    assert counts == Counter({"100"})


def test_similarity_uses_letters_only() -> None:
    """Цифры и пунктуация не влияют на оценку."""
    assert similarity("Кабель 4х2,5", "кабель") == similarity("Кабель", "кабель")


def test_mass_kg_reads_characteristics() -> None:
    """Масса единицы читается из характеристики."""
    assert mass_kg(pos("Полоса", characteristics="Масса ед, кг: 1,57")) == pytest.approx(1.57)
    assert mass_kg(pos("Полоса", characteristics="Масса ед, кг: 1 000")) == pytest.approx(1000.0)
    assert mass_kg(pos("Полоса")) is None


def test_quantity_variants_convert_units() -> None:
    """Тонны и километры переводятся в базовые единицы."""
    assert quantity_variants(pos("Полоса", quantity=0.83, unit="т")) == [(830.0, "кг")]
    assert quantity_variants(pos("Кабель", quantity=1.34, unit="т")) == [(1340.0, "кг")]
    assert quantity_variants(pos("Провод", quantity=1, unit="км")) == [(1000.0, "м")]
    assert quantity_variants(pos("Выключатель", quantity=8, unit="компл")) == [(8.0, "шт")]
    assert quantity_variants(pos("Полоса", quantity=530, unit="м", characteristics="Масса ед, кг: 1,57")) == [
        (530.0, "м"),
        (pytest.approx(832.1), "кг"),
    ]
    assert quantity_variants(pos("Полоса")) == []


def test_quantities_agree_within_one_percent() -> None:
    """Разница до одного процента считается совпадением."""
    assert quantities_agree(
        pos("Полоса", quantity=0.83, unit="т"), pos("Полоса", quantity=832.1, unit="кг")
    )
    assert not quantities_agree(
        pos("Выключатель", quantity=3, unit="шт"), pos("Выключатель", quantity=8, unit="компл")
    )
    assert not quantities_agree(pos("Полоса"), pos("Полоса", quantity=1, unit="кг"))


def test_marks_and_first_noun() -> None:
    """Марки собираются из заглавных слов, первое слово имени обрезается до четырёх букв."""
    assert marks(pos("Опора шинная ОШ-110/II, 4500мм")) == {"ош", "ii"}
    assert marks(pos("Кабель", mark="ВВГнг(А)-LS")) == {"ввгнг", "ls"}
    assert first_noun(pos("50х4 Сталь полосовая")) == "стал"
    assert first_noun(pos("Опора шинная")) == "опор"
    assert first_noun(pos("50х4 100")) == ""
