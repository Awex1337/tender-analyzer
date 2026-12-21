"""Разбор неразобранных таблиц спецификации через LLM."""

from __future__ import annotations

from typing import Any

import pytest

from tender.extract.pdf_spec import TableContext, table_positions
from tender.llm.client import LLMUnavailable
from tender.pdf.table import RawTable


class FakeLLM:
    """Клиент, отвечающий заготовленным JSON и пишущий число вызовов."""

    def __init__(
        self,
        answers: list[dict[str, Any]] | None = None,
        error: Exception | None = None,
    ) -> None:
        self.answers = list(answers or [])
        self.error = error
        self.calls = 0
        self.users: list[str] = []

    def extract_json(self, system: str, user: str, schema: dict, model_cls: type) -> Any:
        self.calls += 1
        self.users.append(user)
        if self.error is not None:
            raise self.error
        return model_cls.model_validate(self.answers.pop(0))


def _table(rows: list[list[str]], header: list[str] | None = None) -> RawTable:
    """Таблица без вертикальных линий: разбор правилами по ней не уверен."""
    return RawTable(
        page=1,
        header=header or ["№ п/п", "Наименование", "Количество", "Ед. изм."],
        rows=rows,
        roles={"name": 1, "qty": 2, "unit": 3},
        ruled=False,
        row_gaps=[12.0] * max(len(rows) - 1, 0),
    )


def _ctx() -> TableContext:
    return TableContext(doc_path="spec.pdf", page=1, table_no=1)


def _answer(row_ids: list[str], name: str, **kwargs: Any) -> dict[str, Any]:
    return {
        "row_ids": row_ids,
        "name": name,
        "mark": None,
        "gost": None,
        "quantity": None,
        "unit": None,
        "note": None,
        "category": None,
        **kwargs,
    }


def test_llm_position_accepted() -> None:
    """Позиция из ответа модели попадает в результат с уверенностью 0.7."""
    table = _table([["Шкаф ЩРН-1", "2", "", ""]])
    llm = FakeLLM([{"rows": [_answer(["r1"], "Шкаф ЩРН-1", quantity=2.0, unit="шт")]}])

    result = table_positions(table, _ctx(), llm)

    assert llm.calls == 1
    assert len(result.positions) == 1
    position = result.positions[0]
    assert position.name == "Шкаф ЩРН-1"
    assert position.quantity == 2.0
    assert position.unit == "шт"
    assert position.confidence == pytest.approx(0.7)
    assert position.sources[0].row == 1


def test_invented_name_dropped() -> None:
    """Позиция с выдуманным наименованием отброшена и учтена в ``dropped``."""
    table = _table([["Кабель ВВГнг(А)-3х4", "", "", ""]])
    llm = FakeLLM([{"rows": [_answer(["r1"], "Насос центробежный Grundfos")]}])

    result = table_positions(table, _ctx(), llm)

    assert result.positions == []
    assert result.dropped == 1
    assert any("не найдено в тексте строк" in warning for warning in result.warnings)


def test_invented_quantity_cleared() -> None:
    """Количество, которого нет в строках, обнулено, уверенность снижена."""
    table = _table([["Кабель ВВГнг(А)-3х4", "120", "", ""]])
    llm = FakeLLM([{"rows": [_answer(["r1"], "Кабель ВВГнг(А)-3х4", quantity=99.0)]}])

    result = table_positions(table, _ctx(), llm)

    assert len(result.positions) == 1
    assert result.positions[0].quantity is None
    assert result.positions[0].confidence == pytest.approx(0.5)


def test_unknown_row_ids_dropped() -> None:
    """Позиция со строками вне пакета отброшена с предупреждением."""
    table = _table([["Шкаф ЩРН-1", "", "", ""]])
    llm = FakeLLM([{"rows": [_answer(["r7"], "Шкаф ЩРН-1")]}])

    result = table_positions(table, _ctx(), llm)

    assert result.positions == []
    assert any("отсутствуют в таблице" in warning for warning in result.warnings)


def test_long_table_batches_with_overlap() -> None:
    """Длинная таблица разбита на пакеты: начало следующего повторяет две строки."""
    # Строки разной длины: пакет закрывается на строке 100, перекрытие — строки 99 и 100.
    rows = [
        [
            f"Кабель силовой ВВГнг(А)-3х16 номер {index} с запасом по длине строки",
            "1",
            "м",
            "",
        ]
        if index % 2
        else [f"Кабель ВВГнг {index}", "1", "м", ""]
        for index in range(1, 201)
    ]
    table = _table(rows)
    llm = FakeLLM(
        [
            {
                "rows": [
                    _answer(
                        ["r1"],
                        "Кабель силовой ВВГнг(А)-3х16 номер 1 с запасом по длине строки",
                    )
                ]
            },
            {"rows": [_answer(["r99"], "Кабель ВВГнг 99")]},
            {
                "rows": [
                    _answer(
                        ["r100"],
                        "Кабель силовой ВВГнг(А)-3х16 номер 100 с запасом по длине строки",
                    )
                ]
            },
            {"rows": [_answer(["r199"], "Кабель ВВГнг 199")]},
            {
                "rows": [
                    _answer(
                        ["r200"],
                        "Кабель силовой ВВГнг(А)-3х16 номер 200 с запасом по длине строки",
                    )
                ]
            },
        ]
    )

    result = table_positions(table, _ctx(), llm)

    assert llm.calls == 5
    # Пакеты перекрываются: начало следующего повторяет две строки предыдущего.
    assert "r99: " in llm.users[1]
    assert "r100: " in llm.users[1]
    assert "r199: " in llm.users[3]
    assert "r200: " in llm.users[3]
    names = [position.name for position in result.positions]
    assert len(names) == len(set(names))


def test_llm_unavailable_falls_back_to_rules() -> None:
    """Недоступная модель: таблица разобрана правилами с уверенностью 0.4."""
    table = _table([["Шкаф ЩРН-1", "2", "", ""]])
    llm = FakeLLM(error=LLMUnavailable("нет ключа"))

    result = table_positions(table, _ctx(), llm)

    assert len(result.positions) == 1
    assert result.positions[0].confidence == pytest.approx(0.4)
    assert any("LLM недоступен" in warning for warning in result.warnings)


def test_clean_table_makes_no_llm_calls() -> None:
    """Чистая таблица разбирается правилами, модель не вызывается."""
    table = _table([["Шкаф ЩРН-1", "2", "", ""]])
    llm = FakeLLM([{"rows": []}])

    result = table_positions(table, _ctx(), llm)

    assert llm.calls == 0
    assert len(result.positions) == 1
    assert result.positions[0].confidence == pytest.approx(0.6)


def test_unclean_table_without_llm() -> None:
    """Неразобранная таблица без модели даёт позиции с уверенностью 0.4."""
    table = _table([["Шкаф ЩРН-1", "2", "шт", ""]], header=["Наименование"])
    table.roles = {}

    result = table_positions(table, _ctx(), None)

    assert len(result.positions) == 1
    assert result.positions[0].confidence == pytest.approx(0.4)
