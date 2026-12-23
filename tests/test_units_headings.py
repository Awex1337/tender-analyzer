"""Единицы и заголовки таблиц спецификации: масса — не единица, итоги — не позиции."""

from __future__ import annotations

from typing import Any

import pytest

from tender.assemble.cleanup import clean_positions
from tender.assemble.compare import mass_kg
from tender.extract.pdf_spec import TableContext, TableResult, _units_in_rows, table_positions
from tender.pdf.table import RawTable, detect_roles
from tender.schema import Category, Position, SourceRef

_MASS = ["Поз.", "Наименование", "Кол.", "Масса ед., кг", "Примечание"]
_UNITS = ["Поз.", "Наименование", "Ед. изм.", "Кол.", "Примечание"]


def _parse(header: list[str], rows: list[list[str]], llm: Any = None) -> TableResult:
    """Разобрать таблицу без файла."""
    table = RawTable(page=1, header=header, roles=detect_roles(header), rows=rows, ruled=True)
    return table_positions(table, TableContext(doc_path="s.pdf", page=1, table_no=1), llm)


def _position(name: str, quantity: float | None = None, **fields: Any) -> Position:
    """Позиция из таблицы PDF."""
    return Position(
        name=name,
        quantity=quantity,
        category=Category.MATERIAL,
        sources=[SourceRef(file="s.pdf", page=1, table=1, row=1)],
        **fields,
    )


class _Model:
    """Модель, которая всем строкам приписывает одну единицу."""

    def __init__(self, unit: str) -> None:
        self.unit = unit

    def extract_json(self, system: str, user: str, schema: dict, model_cls: type) -> Any:
        names = {"r1": "Болт М12", "r2": "Провод ПВ"}
        rows = [
            {"row_ids": [row_id], "name": name, "quantity": 4.0, "unit": self.unit}
            for row_id, name in names.items()
        ]
        return model_cls.model_validate({"rows": rows})


@pytest.mark.parametrize(
    "title",
    ["Масса ед., кг", "Масса единицы, кг", "Масса 1 ед., кг", "Вес ед., кг", "Ед. вес, кг", "Ед., кг", "Вес, кг"],
)
def test_mass_column_is_not_unit(title: str) -> None:
    """Графа массы не становится графой единиц, как бы она ни называлась."""
    header = ["Поз.", "Наименование", "Кол.", title, "Примечание"]

    position = _parse(header, [["1", "Болт М12", "4", "0,1", ""]]).positions[0]

    assert (position.quantity, position.unit) == (4.0, None)
    assert position.characteristics == f"{title}: 0,1"


@pytest.mark.parametrize("title", ["Ед. изм.", "Ед.", "Единица измерения", "Единица"])
def test_unit_column_is_still_found(title: str) -> None:
    """Обычная графа единиц рядом с графой массы работает как раньше."""
    header = ["Поз.", "Наименование", title, "Кол.", "Масса единицы, кг"]

    position = _parse(header, [["1", "Болт М12", "шт.", "4", "0,1"]]).positions[0]

    assert position.unit == "шт"
    assert position.characteristics == "Масса единицы, кг: 0,1"


def test_weight_is_used_as_mass() -> None:
    """Масса берётся и из графы «Вес»."""
    header = ["Наименование", "Кол.", "Вес ед., кг"]

    assert mass_kg(_parse(header, [["Уголок", "4", "4,5"]]).positions[0]) == 4.5


def test_note_about_mass_is_not_unit() -> None:
    """«кг» в примечании рядом с массой поясняет массу; без массы это единица количества."""
    rows = [["1", "Болт М12", "4", "0,1", "кг"], ["2", "Краска", "3", "", "кг"], ["3", "Бетон", "2,4", "", "м3"]]

    positions = _parse(_MASS, rows).positions

    assert [(p.unit, p.note) for p in positions] == [(None, "кг"), ("кг", None), ("м3", None)]


@pytest.mark.parametrize("text", ["чертеже", "0,1", "см. лист 2", "в комплекте", "по проекту"])
def test_foreign_text_is_not_unit(text: str) -> None:
    """Обрывок соседнего текста не становится единицей и не теряется."""
    position = _parse(_UNITS, [["1", "Щит", text, "2", ""]]).positions[0]

    assert (position.unit, position.note) == (None, text)


@pytest.mark.parametrize(
    ("text", "unit"),
    [("шт.", "шт"), ("М", "м"), ("м.п.", "м"), ("кв. м", "м2"), ("компл.", "компл"), ("рулон", "рулон"), ("пара", "пара"), ("метр", "м"), ("ед.", "шт"), ("экз.", "шт"), ("изд.", "шт"), ("комп.", "компл")],
)
def test_real_units_are_kept(text: str, unit: str) -> None:
    """Обычные и редкие единицы читаются."""
    assert _parse(_UNITS, [["1", "Щит", text, "2", ""]]).positions[0].unit == unit


@pytest.mark.parametrize(
    ("title", "unit"),
    [
        ("Кол., шт", "шт"),
        ("Кол-во, шт.", "шт"),
        ("Количество (м)", "м"),
        ("Кол. шт.", "шт"),
        ("Кол-во шт", "шт"),
        ("Кол.\nм", "м"),
        ("Количество, м3", "м3"),
        ("Количество, шт на 1 узел", "шт"),
        ("Кол. (компл.)", "компл"),
        ("Кол.", None),
        ("Кол. на узел", None),
        ("Кол. листов", None),
        ("Количество в проекте", None),
    ],
)
def test_unit_in_quantity_header_spellings(title: str, unit: str | None) -> None:
    """Единица в шапке количества пишется через запятую, в скобках, через пробел и на новой строке."""
    assert _parse(["Наименование", title], [["Реле", "4"], ["Щит", "2"]]).positions[0].unit == unit


@pytest.mark.parametrize(
    "text", ["пачка", "кор.", "барабан", "фл.", "туба", "ведро", "блок", "узел", "порт", "лиц.", "дм3", "группа"]
)
def test_rare_units_are_known(text: str) -> None:
    """Редкие единицы не уходят в примечание и не заменяются на «шт»."""
    position = _parse(_UNITS, [["1", "Щит", text, "2", ""]]).positions[0]

    assert (position.unit, position.note) == (text.rstrip("."), None)


def test_unit_from_quantity_header() -> None:
    """Единица из шапки «Кол., шт» нужна, только если своей нет и количество указано."""
    header = ["Наименование", "Кол., шт", "Ед. изм."]
    rows = [["Реле", "4", ""], ["Провод", "5", "м"], ["Щит", "по месту", ""]]

    assert [p.unit for p in _parse(header, rows).positions] == ["шт", "м", None]


@pytest.mark.parametrize(
    ("header", "tail", "unit", "expected"),
    [
        (_MASS, ["по месту, 4", "0,1", ""], "кг", None),
        (_MASS, ["по месту, 4", "0,1", "кг"], "кг", None),
        (_MASS, ["по месту, 4 шт", "0,1", ""], "шт", "шт"),
        (["Поз.", "Наименование", "Кол., м", "Масса, кг", "Примечание"], ["по месту, 4", "0,1", ""], "м", "м"),
        (_MASS, ["по месту, 4", "", "кг"], "кг", "кг"),
    ],
)
def test_model_unit_is_checked(header: list[str], tail: list[str], unit: str, expected: str | None) -> None:
    """Единица от модели принимается, только если она написана в строке или в графе количества."""
    rows = [["1", "Болт М12", *tail], ["2", "Провод ПВ", *tail]]

    assert [p.unit for p in _parse(header, rows, _Model(unit)).positions] == [expected, expected]


def test_model_unit_from_name_tail() -> None:
    """Единица в конце наименования тоже написана в строке."""
    rows = [["1", "Болт М12, шт", "по месту, 4", "0,1", ""], ["2", "Провод ПВ, м", "по месту, 4", "0,1", ""]]

    assert [p.unit for p in _parse(_MASS, rows, _Model("м")).positions] == [None, "м"]


def test_numbered_heading_is_a_group() -> None:
    """«1 Освещение» над «1.1 …» — заголовок своих подпунктов; номер без подпунктов — позиция без количества."""
    rows = [
        ["1", "Освещение", "", "", ""],
        ["1.1", "Светильник", "шт", "4", ""],
        ["2", "Щит учёта", "", "", ""],
        ["3", "Реле", "шт", "1", ""],
        ["10", "Кабель", "м", "5", ""],
    ]

    positions = _parse(_UNITS, rows).positions

    assert [(p.name, p.group) for p in positions] == [
        ("Светильник", "Освещение"),
        ("Щит учёта", None),
        ("Реле", None),
        ("Кабель", None),
    ]


@pytest.mark.parametrize(
    ("name", "quantity", "reason"),
    [
        ("Итого", 14.0, "итоговая строка"),
        ("ИТОГО по разделу", None, "итоговая строка"),
        ("Всего бетона", 5.0, "итоговая строка"),
        ("Общая масса", 120.0, "итоговая строка"),
        ("Примечание: по месту", None, "примечание"),
        ("Примечания", None, "примечание"),
        ("Стандартные изделия", None, "заголовок раздела"),
        ("Сборные железобетонные конструкции", None, "заголовок раздела"),
        ("Детали и сборочные единицы:", None, "заголовок раздела"),
        ("Кабельная продукция", None, "заголовок раздела"),
        ("Раздел 2. Освещение", None, "заголовок раздела"),
    ],
)
def test_not_a_position(name: str, quantity: float | None, reason: str) -> None:
    """Итоги, примечания и заголовки уходят в отброшенное с причиной."""
    kept, rejected = clean_positions([_position(name, quantity)])

    assert kept == []
    assert [item.reason for item in rejected] == [reason]


@pytest.mark.parametrize(
    "position",
    [
        _position("Комплекты ЗИП", 2.0),
        _position("Детали", None, mark="ДК-1"),
        _position("Щит учёта"),
        _position("Песок, итого объем", 40.0),
        _position("Металлические конструкции опоры ОП-1"),
        _position("Всегодник садовый", 3.0),
    ],
)
def test_real_position_is_kept(position: Position) -> None:
    """Похожие названия настоящих позиций остаются в перечне."""
    kept, rejected = clean_positions([position])

    assert rejected == []
    assert len(kept) == 1


def test_words_of_neighbour_cells_do_not_confirm_unit() -> None:
    """«Блок», «узел» и «порт» в марке и примечании не подтверждают единицу модели, а в графе единиц — да."""
    header = ["Наименование", "Тип, марка", "Ед. изм.", "Кол.", "Примечание"]
    table = RawTable(page=1, header=header, roles=detect_roles(header))

    assert _units_in_rows(table, [["Реле", "блок питания", "", "2", "узел 3, порт 1"]]) == set()
    assert _units_in_rows(table, [["Реле", "", "блок", "2", ""]]) == {"блок"}
