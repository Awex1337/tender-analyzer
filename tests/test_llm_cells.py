"""Тесты разбора ячеек ВОР через LLM на фейковом клиенте."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tender.extract.base import HardCell
from tender.extract.llm_cells import (
    CELLS_SCHEMA,
    CellAnswer,
    CellsAnswer,
    extract_hard_cells,
    make_batches,
    write_unparsed,
)
from tender.llm.client import LLMUnavailable
from tender.llm.prompts import load_prompt

# Текст ячейки про кабель: на него проверяется и валидная позиция, и выдумка.
CABLE_TEXT = "Кабель ВВГнг(А)-3х4, 120 м"


class FakeLLM:
    """Клиент, отвечающий заготовленным JSON и пишущий число вызовов."""

    def __init__(
        self,
        items: list[dict[str, Any]] | None = None,
        error: Exception | None = None,
    ) -> None:
        self.items = items if items is not None else []
        self.error = error
        self.calls = 0
        self.prompts: list[tuple[str, str]] = []

    def extract_json(
        self, system: str, user: str, schema: dict, model_cls: type
    ) -> Any:
        """Записать вызов и вернуть заготовленный ответ или raised исключение."""
        self.calls += 1
        self.prompts.append((system, user))
        if self.error is not None:
            raise self.error
        return model_cls.model_validate({"items": self.items})


def _cell(cell_id: str = "Лист1!A5", text: str = CABLE_TEXT) -> HardCell:
    """Ячейка «Формула» с заполненным контекстом."""
    return HardCell(
        cell_id=cell_id,
        text=text,
        file="vor.xlsx",
        sheet="Лист1",
        table=1,
        section="Электроснабжение",
        work_name="Монтаж кабеля",
        row=5,
    )


def test_valid_position_accepted_with_confidence() -> None:
    """Позиция из текста ячейки попадает в результат с confidence 0.6."""
    llm = FakeLLM(
        items=[
            {
                "cell_id": "Лист1!A5",
                "positions": [
                    {
                        "name": "Кабель ВВГнг(А)-3х4",
                        "mark": None,
                        "quantity": 120.0,
                        "unit": "м",
                        "category": "material",
                    }
                ],
            }
        ]
    )

    result = extract_hard_cells([_cell()], llm)

    assert result.calls == 1
    assert result.unparsed == []
    assert len(result.positions) == 1
    position = result.positions[0]
    assert position.name == "Кабель ВВГнг(А)-3х4"
    assert position.quantity == 120.0
    assert position.unit == "м"
    assert position.category is not None
    assert position.category.value == "material"
    assert position.confidence == 0.6
    assert position.group == "Лист1"
    assert position.section == "Электроснабжение"
    assert position.sources[0].snippet == CABLE_TEXT


@pytest.mark.parametrize(
    ("text", "name", "quantity", "unit"),
    [
        (CABLE_TEXT, "Кабель ВВГнг(А)-3х4", 120, "м"),
        ("Труба Ø50 — 12,5 м", "Труба Ø50", 12.5, "м"),
        ("Труба Ø50, 12.5 м", "Труба Ø50", 12.5, "м"),
        ("Кабель\nВВГнг(А)-3х4 —\n120\u00a0м.", "Кабель ВВГнг(А)-3х4", 120, "м"),
        ("Клемма WDU 5, количество 5 шт.", "Клемма WDU 5", 5, "шт"),
        ("Шкаф — 0 шт.", "Шкаф", 0, "шт"),
        ("Шкаф — 2 штуки", "Шкаф", 2, "шт"),
    ],
)
def test_confirmed_quantity(text: str, name: str, quantity: float, unit: str) -> None:
    llm = FakeLLM(items=[{"cell_id": "A", "positions": [
        {"name": name, "quantity": quantity, "unit": unit}
    ]}])
    result = extract_hard_cells([_cell("A", text)], llm)
    assert result.positions[0].quantity == quantity
    assert result.warnings == []
    assert result.positions[0].flags == []


@pytest.mark.parametrize(
    ("text", "name", "quantity", "unit"),
    [
        ("Кабель 3х4, 120 м", "Кабель 3х4", 999, "м"),
        ("Кабель 3х4", "Кабель 3х4", 4, "м"),
        ("Клемма WDU 2,5", "Клемма WDU 2,5", 2.5, "шт"),
        ("Труба Ø50", "Труба Ø50", 50, "м"),
        ("Автомат 220 В", "Автомат", 220, "В"),
        ("Двигатель 5 кВт", "Двигатель", 5, "кВт"),
        ("Кабель силовой — 120 м", "Кабель силовой", 12, "м"),
        ("Труба стальная — 12,5 м", "Труба стальная", 12, "м"),
        ("Кабель силовой — 12–15 м", "Кабель силовой", 15, "м"),
        ("Кабель силовой — 12 м на комплект, всего 24 м", "Кабель силовой", 12, "м"),
        ("Кабель силовой — 12 м; итого 24 м", "Кабель силовой", 24, "м"),
        ("Кабель силовой — 2 × 5 м", "Кабель силовой", 10, "м"),
        ("Кабель силовой — -5 м", "Кабель силовой", 5, "м"),
        ("Кабель силовой длина 120 м", "Кабель силовой", 120, "м"),
        ("Кабель силовой — 120 м", "Кабель силовой", 120, "шт"),
        ("Кабель силовой — 12 м или 15 м", "Кабель силовой", 12, "м"),
        ("Кабель силовой — 12 или 15 м", "Кабель силовой", 15, "м"),
        ("Кабель силовой ГОСТ 12345", "Кабель силовой", 12345, "шт"),
    ],
)
def test_unconfirmed_quantity_keeps_position(
    text: str, name: str, quantity: float, unit: str
) -> None:
    llm = FakeLLM(items=[{"cell_id": "A", "positions": [
        {"name": name, "quantity": quantity, "unit": unit}
    ]}])
    result = extract_hard_cells([_cell("A", text)], llm)
    position, = result.positions
    assert position.quantity is None
    assert position.flags == ["qty_unverified"]
    assert position.sources[0].snippet == text
    assert "не подтверждено" in result.warnings[0]


def test_quantities_belong_to_each_material() -> None:
    text = "Кабель 3х4 — 120 м; Труба Ø50 — 12,5 м; Шкаф — 2 шт"
    llm = FakeLLM(items=[{"cell_id": "A", "positions": [
        {"name": "Кабель 3х4", "quantity": 120, "unit": "м"},
        {"name": "Труба Ø50", "quantity": 120, "unit": "м"},
        {"name": "Шкаф", "quantity": 2, "unit": "шт"},
    ]}])
    result = extract_hard_cells([_cell("A", text)], llm)
    assert [p.quantity for p in result.positions] == [120, None, 2]
    assert len(result.warnings) == 1


def test_context_cannot_confirm_quantity_and_null_stays_null() -> None:
    llm = FakeLLM(items=[{"cell_id": "A", "positions": [
        {"name": "Кабель силовой", "quantity": 999, "unit": "м"},
        {"name": "Труба стальная", "quantity": None, "unit": "м"},
    ]}])
    cell = _cell("A", "Кабель силовой — 120 м; Труба стальная — 5 м")
    cell.work_name = "Монтаж 999 м"
    result = extract_hard_cells([cell], llm)
    assert [p.quantity for p in result.positions] == [None, None]
    assert result.positions[1].flags == []


def test_model_mark_cannot_hide_another_quantity() -> None:
    llm = FakeLLM(items=[{"cell_id": "A", "positions": [
        {"name": "Кабель силовой", "mark": "12 м", "quantity": 15, "unit": "м"}
    ]}])
    result = extract_hard_cells([_cell("A", "Кабель силовой — 12 м, 15 м")], llm)
    assert result.positions[0].quantity is None


def test_invented_position_dropped_with_warning() -> None:
    """Позиция, которой нет в тексте ячейки, отбрасывается с предупреждением."""
    llm = FakeLLM(
        items=[
            {
                "cell_id": "Лист1!A5",
                "positions": [
                    {
                        "name": "Трансформатор силовой ТМГ",
                        "mark": None,
                        "quantity": 1.0,
                        "unit": "шт",
                        "category": "equipment",
                    }
                ],
            }
        ]
    )

    result = extract_hard_cells([_cell()], llm)

    assert result.positions == []
    assert result.unparsed == []
    assert len(result.warnings) == 1
    assert "не найдена в тексте ячейки" in result.warnings[0]


def test_unknown_cell_id_dropped() -> None:
    """Ответ на несуществующий cell_id отбрасывается, ячейка остаётся неразобранной."""
    llm = FakeLLM(
        items=[
            {
                "cell_id": "Лист1!Z99",
                "positions": [
                    {
                        "name": "Кабель ВВГнг(А)-3х4",
                        "mark": None,
                        "quantity": 120.0,
                        "unit": "м",
                        "category": "material",
                    }
                ],
            }
        ]
    )

    result = extract_hard_cells([_cell()], llm)

    assert result.positions == []
    assert [cell.cell_id for cell in result.unparsed] == ["Лист1!A5"]
    assert any("неизвестную ячейку" in warning for warning in result.warnings)


def test_missing_llm_sends_all_cells_to_unparsed(tmp_path: Path) -> None:
    """Без LLM все ячейки уходят в unparsed, отчёт записывается на диск."""
    cells = [_cell("Лист1!A5"), _cell("Лист1!A6", "Трансформатор ТМГ-1000/10, 1 шт")]
    path = tmp_path / "unparsed.md"

    result = extract_hard_cells(cells, None)
    write_unparsed(result.unparsed, path)

    assert result.positions == []
    assert result.warnings == []
    assert [cell.cell_id for cell in result.unparsed] == ["Лист1!A5", "Лист1!A6"]
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# Неразобранные ячейки")
    assert "## Лист1!A5" in text
    assert "## Лист1!A6" in text
    assert CABLE_TEXT in text


def test_llm_unavailable_goes_to_unparsed_without_exception() -> None:
    """Недоступный LLM даёт предупреждение и неразобранные ячейки."""
    llm = FakeLLM(error=LLMUnavailable("нет соединения"))
    cells = [_cell("Лист1!A5"), _cell("Лист1!A6", "Лоток кабельный 10 м")]

    result = extract_hard_cells(cells, llm)

    assert result.positions == []
    assert [cell.cell_id for cell in result.unparsed] == ["Лист1!A5", "Лист1!A6"]
    assert result.warnings and result.warnings[0].startswith("LLM недоступен:")


def test_make_batches_limits_cells_and_chars() -> None:
    """65 коротких ячеек при лимите 30 дают три пакета."""
    cells = [_cell(f"Лист1!A{index}", "Кабель 10 м") for index in range(65)]

    batches = make_batches(cells)

    assert [len(batch) for batch in batches] == [30, 30, 5]
    assert [cell.cell_id for batch in batches for cell in batch] == [
        cell.cell_id for cell in cells
    ]


def test_make_batches_splits_oversized_cell() -> None:
    """Одна ячейка длиннее лимита образует отдельный пакет."""
    cells = [_cell("Лист1!A5", "Кабель 10 м"), _cell("Лист1!A6", "x" * 5000)]

    batches = make_batches(cells, max_cells=30, max_chars=1000)

    assert [len(batch) for batch in batches] == [1, 1]


def test_load_prompt_common_is_short() -> None:
    """Промпт common непустой и не длиннее 2500 символов."""
    text = load_prompt("common")

    assert text.strip()
    assert len(text) <= 2500


def test_cells_schema_is_strict() -> None:
    """Схема ответа перечисляет все ключи и запрещает лишние поля."""
    position = CELLS_SCHEMA["properties"]["items"]["items"]["properties"]["positions"][
        "items"
    ]

    assert position["additionalProperties"] is False
    assert set(position["required"]) == {"name", "mark", "quantity", "unit", "category"}
    assert CELLS_SCHEMA["required"] == ["items"]
    assert CellAnswer.model_json_schema()["title"] == "CellAnswer"
    assert CellsAnswer.model_json_schema()["title"] == "CellsAnswer"


@pytest.mark.parametrize(
    ("text", "name", "mark", "number", "unit"),
    [
        ("Бак объёмом=40 л.", "Бак объёмом", None, 40, "л"),
        ("Профиль длина=6 м.", "Профиль", "длина", 6, "м"),
        ("Смесь в мешках массой=25 кг.", "Смесь в мешках массой", None, 25, "кг"),
        ("Ёмкость объёмом 20 л – 40 л", "Ёмкость", "объёмом 20 л", 40, "л"),
        ("Панель шириной 2 м", "Панель", "шириной", 2, "м"),
        ("Труба 12,5 м\nКран =2 шт.", "Труба 12", None, 5, "м"),
        ("Труба 12.5 м", "Труба", "12", 5, "м"),
        ("Лента 12 – 15 м\nНож =1 шт.", "Лента 12", None, 15, "м"),
        ("Лента 12 — 15 шт", "Лента 12", None, 15, "шт"),
        ("Лента от 12 — 15 шт", "Лента от 12", None, 15, "шт"),
        ("Профиль ДН 12–15 шт", "Профиль ДН 12", None, 15, "шт"),
        ("Труба Ду 50 — 4 шт", "Труба Ду", None, 50, "шт"),
        ("Клемма WDU 2,5 — 10 шт", "Клемма WDU 2", None, 5, "шт"),
        ("Бак 40 л количество=2 шт", "Бак", None, 40, "л"),
        ("Канистра 20 л — 3 штуки", "Канистра", None, 20, "л"),
        ("Кабель =12 м — 8 шт", "Кабель", "=12 м", 8, "шт"),
        ("Шнур 12 м — 15 м", "Шнур 12 м", None, 15, "м"),
        ("Лента 12 - 15 м", "Лента", "12", 15, "м"),
        ("Кабель =12 м; Трос =8 м.", "Кабель", "=12 м; Трос", 8, "м"),
        ("Кабель =12 м, Трос =8 м.", "Кабель =12 м, Трос", None, 8, "м"),
        ("Кабель =12 м или 15 м", "Кабель", "=12 м или", 15, "м"),
        ("Груз =1 250 кг", "Груз", "=1", 250, "кг"),
    ],
)
def test_model_fields_cannot_change_source_boundaries(text, name, mark, number, unit):
    pos = {"name": name, "mark": mark, "quantity": number, "unit": unit}
    result = extract_hard_cells([_cell("A", text)], FakeLLM([{"cell_id": "A", "positions": [pos]}]))
    position, = result.positions
    assert position.quantity is None
    assert position.flags == ["qty_unverified"]
    assert position.sources[0].snippet == text
    assert "не подтверждено" in result.warnings[0]


@pytest.mark.parametrize(
    ("text", "name", "mark", "number", "unit"),
    [
        ("Бак 40 л количество=2 шт", "Бак 40 л", None, 2, "шт"),
        ("Бак 40 л количество=2 шт", "Бак", None, 2, "шт"),
        ("Труба Ду 50 — 4 шт\nКран =2 шт", "Труба Ду 50", None, 4, "шт"),
        ("Клемма WDU 2,5 — 10 шт\nКран =2 шт", "Клемма WDU 2,5", None, 10, "шт"),
        ("Клемма WDU 2,5 — 10 шт\nКран =2 шт", "Клемма", "WDU 2,5", 10, "шт"),
        ("Канистра 20 л — 3 штуки", "Канистра 20 л", None, 3, "штуки"),
        ("Баллон 8 кг — 5 шт", "Баллон", "8 кг", 5, "шт"),
        ("Бак объёмом=40 л — 2 шт.", "Бак", None, 2, "шт"),
        ("Ёмкость — 2 шт.", "Ёмкость", None, 2, "шт"),
        ("Провод длиной 2 м, количество 10 м", "Провод", None, 10, "м"),
        ("Лента А =7 м; Лента Б =3 м", "Лента", "А", 7, "м"),
        ("Бак объёмом=40 л — 2 шт.", "Бак объёмом=40 л", None, 2, "шт"),
        ("Профиль длина=6 м, количество 4 шт.", "Профиль", "длина=6 м", 4, "шт"),
        ("Кабель ВВГ 3×4 — 20 м", "Кабель", "ВВГ 3×4", 20, "м"),
        ("Хомут =2 штуки", "Хомут", None, 2, "штуки"),
    ],
)
def test_explicit_count_with_characteristics_or_unit_alias(text, name, mark, number, unit):
    pos = {"name": name, "mark": mark, "quantity": number, "unit": unit}
    result = extract_hard_cells([_cell("A", text)], FakeLLM([{"cell_id": "A", "positions": [pos]}]))
    position, = result.positions
    assert position.quantity == number
    assert position.unit == ("шт" if unit == "штуки" else unit)
    assert not result.warnings


@pytest.mark.parametrize("separator", ["; ", "\n", ", "])
def test_per_item_scope_is_local(separator):
    text = separator.join(["Лента =2 м на комплект", "Провод =12 м", "Бак объёмом=40 л"])
    positions = [
        {"name": "Лента", "quantity": 2, "unit": "м"},
        {"name": "Провод", "quantity": 12, "unit": "м"},
        {"name": "Бак", "mark": "объёмом", "quantity": 40, "unit": "л"},
    ]
    result = extract_hard_cells([_cell("A", text)], FakeLLM([{"cell_id": "A", "positions": positions}]))
    assert [p.quantity for p in result.positions] == [None, 12, None]
    assert len(result.warnings) == 2


@pytest.mark.parametrize("template", ["{}; {}", "1. {}\n2. {}", "1) {}; 2) {}", "{} , {}"])
def test_source_list_independent_of_model_order_and_omissions(template):
    text = template.format("Кабель силовой =120 м", "Труба стальная =12,5 м")
    cable = {"name": "Кабель силовой", "quantity": 120, "unit": "м"}
    pipe = {"name": "Труба стальная", "quantity": 12.5, "unit": "м"}
    for positions in ([cable, pipe], [pipe, cable], [cable], [pipe]):
        llm = FakeLLM([{"cell_id": "A", "positions": positions}])
        result = extract_hard_cells([_cell("A", text)], llm)
        assert [(p.name, p.quantity) for p in result.positions] == [
            (p["name"], p["quantity"]) for p in positions
        ]
        assert not result.warnings
