"""Тесты чистых функций сравнения позиций."""

from __future__ import annotations

from collections import Counter

import pytest

from tender.assemble.compare import (
    compare_text,
    first_noun,
    mass_kg,
    marks,
    numbers,
    quantities_agree,
    quantity_variants,
    same_item,
    similarity,
    sum_key,
)
from tender.schema import Position


def pos(name: str, **kwargs: object) -> Position:
    """Собрать позицию с обязательным наименованием."""
    return Position(name=name, **kwargs)  # type: ignore[arg-type]


# --- compare_text -------------------------------------------------------------


def test_compare_text_adds_mark_absent_from_name() -> None:
    p = pos("Кабель, с медной жилой, изоляцией и оболочкой из ПВХ", mark="ВВГнг(А)-LS-5х16-1")
    assert compare_text(p) == "кабель, с медной жилой, изоляцией и оболочкой из пвх ввгнг-ls-5х16-1"


def test_compare_text_skips_mark_inside_name() -> None:
    p = pos("Кабель контрольный КВВГнг(А)-LS 4х2,5", mark="КВВГнг(А)-LS 4х2,5")
    assert compare_text(p) == "кабель контрольный кввгнг-ls 4х2,5"


def test_compare_text_appends_short_characteristics() -> None:
    p = pos("Полоса стальная ГОСТ 103-2006", characteristics="50х4")
    assert compare_text(p) == "полоса стальная 50х4"


def test_compare_text_skips_mass_characteristics() -> None:
    p = pos("50х4 Сталь полосовая", characteristics="Масса ед, кг: 1,57")
    assert compare_text(p) == "50х4 сталь полосовая"


def test_compare_text_skips_params_when_digits_present() -> None:
    p = pos("Сталь полосовая 50х4 мм", characteristics="50х4")
    assert compare_text(p) == "сталь полосовая 50х4 мм"


def test_compare_text_fixes_mojibake() -> None:
    # «Áîëò Ì12õ60» прочитано как Latin-1 вместо cp1251.
    p = pos("Áîëò Ì12õ60")
    assert compare_text(p) == "болт м12х60"


# --- sum_key ------------------------------------------------------------------


def test_sum_key_drops_punctuation_and_brackets() -> None:
    p = pos("Опора шинная ОШ-110/II, 4500мм", mark="ОШ-110/II")
    # Заменяются только «.», «,», «;», «:» вне цифр; дефис и слэш сохраняются.
    assert sum_key(p) == "опора шинная ош-110/ii 4500мм"


# --- numbers ------------------------------------------------------------------


def test_numbers_splits_sizes_and_counts() -> None:
    sizes, counts = numbers(compare_text(pos("Сталь полосовая 50х4 мм")))
    assert sizes == {"50х4"}
    # Число входит в размер, а размеры из «прочих чисел» исключаются.
    assert counts == Counter()


def test_numbers_removes_voltage_and_unit_digits() -> None:
    sizes, counts = numbers(compare_text(pos("Кабель ВВГнг(А)-LS 5х16-660 10 мм2")))
    assert sizes == {"5х16"}
    assert counts == Counter({"10"})


# --- similarity ---------------------------------------------------------------


def test_similarity_truncates_long_words() -> None:
    set_ratio, sort_ratio = similarity("Выключатель вакуумный", "Вакуумные выключатели")
    assert set_ratio == 100.0
    assert sort_ratio == 100.0


# --- mass_kg -----------------------------------------------------------------


def test_mass_kg_reads_grouped_number() -> None:
    p = pos("Полоса", characteristics="Масса 1 ед, кг: 1 032,5")
    assert mass_kg(p) == 1032.5


def test_mass_kg_missing() -> None:
    assert mass_kg(pos("Полоса", characteristics="50х4")) is None


# --- quantity_variants -------------------------------------------------------


def test_quantity_variants_converts_units() -> None:
    assert quantity_variants(pos("Полоса", quantity=0.83, unit="т")) == [(830.0, "кг")]
    assert quantity_variants(pos("Кабель", quantity=1.34, unit="т")) == [(1340.0, "кг")]
    assert quantity_variants(pos("Рама", quantity=8, unit="компл")) == [(8.0, "шт")]


def test_quantity_variants_uses_mass() -> None:
    p = pos("Полоса", quantity=530, unit="м", characteristics="Масса ед, кг: 1,57")
    assert quantity_variants(p) == [(530.0, "м"), (832.1, "кг")]


def test_quantity_variants_empty_without_quantity() -> None:
    assert quantity_variants(pos("Полоса", unit="т")) == []


def test_quantities_agree_within_one_percent() -> None:
    a = pos("Полоса", quantity=0.83, unit="т")
    b = pos("Полоса", quantity=832.1, unit="кг")
    assert quantities_agree(a, b)


def test_quantities_disagree_beyond_tolerance() -> None:
    a = pos("Выключатель", quantity=8, unit="компл")
    b = pos("Выключатель", quantity=3, unit="шт")
    assert not quantities_agree(a, b)


# --- marks и first_noun ------------------------------------------------------


def test_marks_collects_uppercase_words() -> None:
    assert marks(pos("Опора шинная ОШ-110/II, 4500мм", mark="ОШ-110/II")) == {"ош", "ii"}


def test_marks_skip_standards_and_single_letters() -> None:
    assert marks(pos("Болт ГОСТ 103-2006 М12х60")) == set()


def test_first_noun_truncates() -> None:
    assert first_noun(pos("Выключатель вакуумный")) == "выкл"
    assert first_noun(pos("Медь")) == "медь"


def test_first_noun_skips_short_words() -> None:
    # «50х4» и «полосовая» не подходят: «х» короче четырёх букв, а «полосовая»
    # идёт после «сталь».
    assert first_noun(pos("50х4 Сталь полосовая")) == "стал"
    assert first_noun(pos("Опора шинная ОШ-110/II, 4500мм")) == "опор"
    assert first_noun(pos("Кабель из ПВХ")) == "кабе"


# --- same_item: совпадения ----------------------------------------------------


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
            pos("Сталь полосовая 50х4 мм", quantity=832.1, unit="кг"),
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
    assert same_item(a, b) is not None


# --- same_item: не совпадения -------------------------------------------------


@pytest.mark.parametrize(
    ("a", "b"),
    [
        (pos("Кабель ВВГнг 3х4", quantity=100, unit="м"), pos("Кабель ВВГнг 5х35", quantity=100, unit="м")),
        (
            pos("Опора шинная ОШ-110/II, 4500мм", quantity=12, unit="шт"),
            pos("Шинная опора (высота не менее 2500 мм)", mark="ОШ-110/II", quantity=12, unit="шт"),
        ),
        (
            pos("Зажим аппаратный А2А-120-2", quantity=50, unit="шт"),
            pos("Зажим аппаратный А2А-120-3", quantity=50, unit="шт"),
        ),
        (
            pos("Вакуумные выключатели 35 кВ", quantity=3, unit="шт"),
            pos("Выключатель вакуумный", quantity=8, unit="компл"),
        ),
        (pos("Рама опорная Р-1", quantity=8, unit="компл"), pos("Рама опорная Р-2", quantity=8, unit="компл")),
        (
            pos("Реле промежуточное РП-1", quantity=10, unit="шт"),
            pos("Реле указательное РУ-1", quantity=10, unit="шт"),
        ),
        (pos("Болт М12х60", quantity=100, unit="шт"), pos("Болт М16х60", quantity=100, unit="шт")),
        (pos("Болт М12х60", quantity=100, unit="шт"), pos("Шайба М12х60", quantity=100, unit="шт")),
    ],
)
def test_same_item_rejects(a: Position, b: Position) -> None:
    assert same_item(a, b) is None
