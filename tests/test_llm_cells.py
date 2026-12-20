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
