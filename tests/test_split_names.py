"""Название, разрезанное линиями таблицы: продолжение приклеивается, остальное нет."""

from __future__ import annotations

import pytest

from tender.extract.pdf_spec import TableContext, table_positions
from tender.extract.split_names import continues_name
from tender.pdf.layout import PageLayout, Rule, Word
from tender.pdf.table import find_tables

# Границы граф придуманного листа и высота строки сетки.
_BORDERS = (40.0, 80.0, 180.0, 440.0, 500.0)
_HEADER = ("Поз.", "Марка", "Наименование", "Кол.")
_STEP = 20.0


def _positions(rows: list[tuple[str, str, str, str]]):
    """Позиции листа, где линия проведена под каждой строкой текста."""
    words, rules = [], [Rule(x0=40, x1=500, top=100, bottom=100)]
    for index, row in enumerate([_HEADER, *rows]):
        top = 100 + index * _STEP
        for left, text in zip(_BORDERS, row):
            x = left + 4
            for part in text.split():
                width = 4.0 * len(part)
                words.append(Word(text=part, x0=x, x1=x + width, top=top + 5, bottom=top + 15, size=10))
                x += width + 3
        rules.append(Rule(x0=40, x1=500, top=top + _STEP, bottom=top + _STEP))
    bottom = 100 + (len(rows) + 1) * _STEP
    borders = [Rule(x0=x, x1=x, top=100, bottom=bottom) for x in _BORDERS]
    sheet = PageLayout(
        number=1, width=600, height=800, words=words, h_rules=rules, v_rules=borders, stamp_top=None
    )
    [table] = find_tables(sheet)
    return table_positions(table, TableContext(doc_path="лист.pdf", page=1, table_no=1)).positions


def test_name_cut_by_rules_is_joined() -> None:
    """Продолжение без номера и количества уходит в название, марка в конце не теряется."""
    first, second = _positions([
        ("1", "", "Шланг напорный, с резиновыми", "40"),
        ("", "", "слоями, с оплёткой из", ""),
        ("", "", "капрона", ""),
        ("", "", "ШНРг(Б)-ТМ 7х9", ""),
        ("2", "", "Фонарь переносной", "3"),
        ("", "", "складной, 9 Вт", ""),
    ])
    assert first.name == "Шланг напорный, с резиновыми слоями, с оплёткой из капрона ШНРг(Б)-ТМ 7х9"
    assert first.quantity == 40
    assert (second.name, second.quantity, second.group) == ("Фонарь переносной складной, 9 Вт", 3, None)


@pytest.mark.parametrize(
    "title", ["Материалы", "Трубная продукция", "2. Трубная продукция", "ОРУ 77 кВ", "Узлы ЩК-7:"]
)
def test_group_title_is_not_joined(title: str) -> None:
    """Заголовок группы остаётся заголовком и после названия с запятой, и после разрезанного."""
    first, second, third = _positions([
        ("1", "", "Бак с крышкой,", "5"),
        ("", "", title, ""),
        ("2", "", "Щиток навесной", "1"),
        ("", "", "металлический", ""),
        ("", "", title, ""),
        ("3", "", "Болт", "8"),
    ])
    assert first.name == "Бак с крышкой"
    assert (second.name, second.group) == ("Щиток навесной металлический", title.strip(":"))
    assert (third.name, third.group) == ("Болт", title.strip(":"))


def test_next_position_is_not_joined() -> None:
    """Две позиции подряд не слипаются, даже если у второй количество стоит в нижней строке."""
    names = [(p.name, p.quantity) for p in _positions([
        ("1", "", "Труба стальная", "12"),
        ("2", "", "Труба гибкая", "7"),
        ("", "", "Короб сварной", ""),
        ("3", "", "оцинкованный", "9"),
    ])]
    assert names == [("Труба стальная", 12), ("Труба гибкая", 7), ("оцинкованный", 9)]


def test_mark_is_continued_with_name() -> None:
    """Обе графы разрезаны: марка продолжается вместе с названием, оборванным на запятой."""
    [lamp] = _positions([
        ("1", "ПР 7", "Прожектор, 930 лм,", "4"),
        ("", "МИНИ К", "AB/CD, IP43", ""),
    ])
    assert (lamp.name, lamp.mark) == ("Прожектор, 930 лм, AB/CD, IP43", "ПР 7 МИНИ К")


def test_parts_title_opens_group() -> None:
    """«в составе:» названием не становится: ниже идут части изделия."""
    panel, breaker = _positions([
        ("1", "", "Щит распределительный", "1"),
        ("", "", "на 70 А", ""),
        ("", "", "в составе:", ""),
        ("1.1", "QF1", "Выключатель", "2"),
    ])
    assert panel.name == "Щит распределительный на 70 А"
    assert (breaker.name, breaker.group) == ("Выключатель", "в составе")


@pytest.mark.parametrize(
    ("name", "text", "expected"),
    [
        ("Ящик серии", "ЯЩ-210х340-IP21", True),
        ("Уголок", "ГОСТ 1234-80", True),
        ("Насос с баком и", "1 клапан", True),
        ("Реле на ток 7 А", "45 мА, серия Б", True),
        ("Реле", "* - уточняется", False),
        ("Реле", "- по проекту", False),
        ("Площадка", "0012.0-АБВ-КР-02", False),
        ("Окраска согласно", "0012.0-АБВ-КР-02", False),
        ("Реле, 5 А,", "УХЛ5", True),
        ("Реле, 5 А,", "КТП-2", False),
        ("", "слоями", False),
    ],
)
def test_continues_name(name: str, text: str, expected: bool) -> None:
    """Признаки продолжения по тексту двух строк."""
    assert continues_name(name, text) is expected
