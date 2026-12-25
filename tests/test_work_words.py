"""Узнавание работ и машин по словам (придуманные названия)."""

from __future__ import annotations

import pytest

from tender.extract.base import job_unit
from tender.work_words import (
    JobKind,
    is_priced_work,
    joined_name,
    looks_verbal,
    name_kind,
    names_supply_too,
    title_kind,
)


@pytest.mark.parametrize(
    ("title", "kind"),
    [
        ("Ведомость объёмов работ", JobKind.BUILD),
        ("Таблица 4 – Объемы строительно-монтажных работ", JobKind.BUILD),
        ("Демонтажные работы", JobKind.DEMOUNT),
        ("Пусконаладочные работы", JobKind.TEST),
        ("Программа приёмо-сдаточных испытаний", JobKind.TEST),
        ("Потребность в строительных машинах и механизмах", JobKind.MACHINE),
        ("Спецификация оборудования", None),
        ("Количество отходов при производстве работ", None),
        ("Численность работающих", None),
    ],
)
def test_title_kind(title: str, kind: JobKind | None) -> None:
    """Вид таблицы виден по подписи."""
    assert title_kind(title) is kind


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("Измерение сопротивления петли", JobKind.TEST),
        ("Внешний осмотр ящика", JobKind.TEST),
        ("Снятие векторных диаграмм", JobKind.TEST),
        ("1.2 Снятие крышки", JobKind.DEMOUNT),
        ("Демонтаж полки", JobKind.DEMOUNT),
        ("Укладка плитки", JobKind.BUILD),
        ("Грунтовка поверхностей стен", JobKind.BUILD),
        ("Грунтовка ГФ-000", None),
        ("Устройство песчаного основания", JobKind.BUILD),
        ("Устройство защиты УЗ-1", None),
        ("Монтажная пена", None),
        ("Монтажный провод", None),
        ("Кабель силовой", None),
        ("Испытательный блок", None),
        ("Измерительный прибор", None),
    ],
)
def test_name_kind(name: str, kind: JobKind | None) -> None:
    """Работа узнаётся по названию, а похожий на неё товар — нет."""
    assert name_kind(name) is kind


def test_ambiguous_names() -> None:
    """Расценка, работа с материалом и отглагольное название без слова из списков."""
    assert is_priced_work("Ящик, устанавливаемый на стене")
    assert not is_priced_work("Ящик настенный")
    assert names_supply_too("Устройство бетонной подготовки")
    assert not names_supply_too("Измерение сопротивления")
    assert looks_verbal("Просеивание золы")
    assert not looks_verbal("Заземление переносное")


def test_joined_name() -> None:
    """Название, разрезанное таблицей, собирается только под названием работы."""
    assert joined_name("утечки прибора", "Измерение тока") == "Измерение тока утечки прибора"
    assert joined_name("Прибор", "Измерение тока") is None
    assert joined_name("прибор", "Приборы учёта") is None


@pytest.mark.parametrize(
    ("raw", "unit"),
    [("100 шт.", "100 шт"), ("1 000 м3", "1000 м3"), ("1 точка", "точка"), ("шт.", "шт"), ("м 3", "м3"), ("", None)],
)
def test_job_unit_keeps_multiplier(raw: str, unit: str | None) -> None:
    """Множитель единицы меняет цену работы, поэтому он сохраняется."""
    assert job_unit(raw) == unit


@pytest.mark.parametrize(
    "name",
    [
        "Сборка ЯЩ-10",
        "Теплоизоляция трубная 20 мм",
        "Маркировка кабельная",
        "Затяжка железобетонная",
        "Заделка кабельная",
        "Прокладка резиновая",
        "Облицовка керамическая",
    ],
)
def test_goods_named_like_work_are_doubtful(name: str) -> None:
    """Товар с названием работы сам в работы не уходит: о нём спрашивают модель."""
    assert name_kind(name) is None
    assert looks_verbal(name)


def test_insulation_is_work_and_material() -> None:
    """Изоляция труб — работа, но материал из строки не пропадает."""
    assert name_kind("Теплоизоляция трубопроводов") is JobKind.BUILD
    assert names_supply_too("Теплоизоляция трубопроводов")


@pytest.mark.parametrize(
    "title",
    [
        "Спецификация оборудования и механизмов",
        "Оборудование взамен демонтируемого",
        "Спецификация оборудования для пусконаладочных работ",
        "Ведомость объёмов работ и материалов",
        "Материалы для монтажных работ",
    ],
)
def test_mixed_title_has_no_kind(title: str) -> None:
    """Подпись, где названа и поставка, вид строк не задаёт."""
    assert title_kind(title) is None


@pytest.mark.parametrize(
    ("title", "kind"),
    [
        ("Потребность в машинах, механизмах и оборудовании", JobKind.MACHINE),
        ("Ведомость демонтируемого оборудования", JobKind.DEMOUNT),
        ("Объем испытаний электрооборудования", JobKind.TEST),
        ("Ведомость объемов работ по монтажу оборудования", JobKind.BUILD),
    ],
)
def test_equipment_as_object_of_work(title: str, kind: JobKind) -> None:
    """Оборудование, над которым работают, подпись смешанной не делает."""
    assert title_kind(title) is kind
