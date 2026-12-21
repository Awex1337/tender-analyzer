"""Модельный разбор таблицы сохраняет массы и поставщиков в характеристиках."""

from __future__ import annotations

from pathlib import Path

from tender.extract import pdf_spec
from tender.extract.pdf_spec import (
    SpecAnswer,
    SpecRow,
    TableContext,
    TableResult,
    _apply_answer,
    _llm_positions,
)
from tender.pdf.table import RawTable

#: Заголовки колонок синтетической таблицы.
_HEADER = ["№", "Наименование", "Кол-во", "Ед. изм.", "Масса, кг", "Поставщик"]

#: Строки таблицы: количество записано с текстом («10 шт»), массы заполнены.
_ROWS = [
    ["1", "Корпус стальной", "10 шт", "шт", "25,5", "Завод М"],
    ["2", "Крышка люка", "2 шт", "шт", "3,0", "Завод М"],
]

#: Наименования позиций, которые вернула фейковая модель.
_NAMES = ["Корпус стальной", "Крышка люка"]


def _table() -> RawTable:
    """Синтетическая нечистая таблица: роли есть, количество записано с текстом."""
    return RawTable(
        header=list(_HEADER),
        rows=[list(row) for row in _ROWS],
        roles={"name": 1, "qty": 2, "unit": 3, "mass": 4, "supplier": 5},
        row_gaps=[12.0, 12.0],
        page=1,
        caption="",
        ruled=True,
    )


def _ctx() -> TableContext:
    """Контекст таблицы синтетического документа."""
    return TableContext(doc_path="SPEC/1.pdf", page=1, table_no=1)


class FakeLLM:
    """Модель-заглушка: отдаёт заготовленные позиции по номерам строк."""

    def __init__(self) -> None:
        self.calls = 0

    def extract_json(self, system: str, user: str, schema: dict, model_cls: type):
        """Ответ модели: две позиции, каждая — по одной строке таблицы."""
        self.calls += 1
        return SpecAnswer(
            rows=[
                SpecRow(row_ids=[f"r{offset + 1}"], name=name)
                for offset, name in enumerate(_NAMES)
            ]
        )


def test_apply_answer_fills_characteristics_from_first_row() -> None:
    """Характеристики берутся из первой строки позиции, где они нашлись."""
    table = _table()
    batch = [(1, list(_ROWS[0])), (2, list(_ROWS[1]))]
    result = TableResult()

    _apply_answer(
        SpecAnswer(
            rows=[
                SpecRow(row_ids=["r1"], name="Корпус стальной"),
                SpecRow(row_ids=["r2"], name="Крышка люка"),
            ]
        ),
        batch,
        _ctx(),
        result,
        set(),
        table,
    )

    assert len(result.positions) == 2
    assert result.positions[0].characteristics == "Масса, кг: 25,5; Поставщик: Завод М"
    assert result.positions[1].characteristics == "Масса, кг: 3,0; Поставщик: Завод М"


def test_apply_answer_without_table_keeps_characteristics_none() -> None:
    """Без таблицы характеристики остаются пустыми."""
    batch = [(1, list(_ROWS[0]))]
    result = TableResult()

    _apply_answer(
        SpecAnswer(rows=[SpecRow(row_ids=["r1"], name="Корпус стальной")]),
        batch,
        _ctx(),
        result,
        set(),
        None,
    )

    assert len(result.positions) == 1
    assert result.positions[0].characteristics is None


def test_llm_positions_passes_table_to_apply_answer() -> None:
    """Разбор нечистой таблицей модели сохраняет массы в характеристиках."""
    table = _table()
    llm = FakeLLM()
    result = TableResult()

    assert _llm_positions(table, _ctx(), llm, result) is True
    assert llm.calls == 1
    assert [position.characteristics for position in result.positions] == [
        "Масса, кг: 25,5; Поставщик: Завод М",
        "Масса, кг: 3,0; Поставщик: Завод М",
    ]
