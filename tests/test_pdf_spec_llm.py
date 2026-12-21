"""Разбор нечистых таблиц спецификации через LLM."""

from __future__ import annotations

import re
from typing import Any

import pytest

from tender.extract import pdf_spec
from tender.extract.pdf_spec import TableContext, table_positions
from tender.llm.client import LLMUnavailable
from tender.pdf.table import RawTable


class FakeLLM:
    """Клиент, отвечающий заготовленным JSON и считающий вызовы."""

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


def _unclean(rows: list[list[str]]) -> RawTable:
    """Нечистая таблица: количество в строках не числовое, разбор правилами не уверен."""
    return RawTable(
        page=1,
        header=["Наименование", "Кол.", "Ед. изм.", "Примечание"],
        rows=rows,
        roles={"name": 0, "qty": 1, "unit": 2, "note": 3},
        ruled=True,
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
    table = _unclean([["Шкаф ЩРН-1", "по месту, 2", "шт", ""]])
    llm = FakeLLM([{"rows": [_answer(["r1"], "Шкаф ЩРН-1", quantity=2.0, unit="шт.")]}])

    result = table_positions(table, _ctx(), llm)

    assert llm.calls == 1
    assert result.llm_calls == 1
    assert len(result.positions) == 1
    position = result.positions[0]
    assert position.name == "Шкаф ЩРН-1"
    assert position.quantity == 2.0
    assert position.unit == "шт"
    assert position.confidence == pytest.approx(0.7)
    assert position.sources[0].row == 1


def test_user_text_format() -> None:
    """Пользовательский текст: строка «Столбцы: …» и строки «r<номер>: …»."""
    table = _unclean([["Кабель КВВГ 4х1,5", "по месту", "м", ""]])
    llm = FakeLLM([{"rows": []}])

    table_positions(table, _ctx(), llm)

    lines = llm.users[0].splitlines()
    assert lines[0] == "Столбцы: Наименование | Кол. | Ед. изм. | Примечание"
    assert lines[1].startswith("r1: Кабель КВВГ 4х1,5 | по месту | м")


def test_invented_name_dropped() -> None:
    """Позиция с выдуманным наименованием отброшена и учтена в ``dropped``."""
    table = _unclean([["Кабель ВВГнг(А)-3х4", "по месту", "", ""]])
    llm = FakeLLM([{"rows": [_answer(["r1"], "Насос центробежный")]}])

    result = table_positions(table, _ctx(), llm)

    assert result.positions == []
    assert result.dropped == 1
    assert any("не найдено в тексте строк" in warning for warning in result.warnings)


def test_invented_quantity_cleared() -> None:
    """Количество, которого нет в строках, обнулено, уверенность снижена на 0.2."""
    table = _unclean([["Кабель ВВГнг(А)-3х4", "по месту, 120", "", ""]])
    llm = FakeLLM([{"rows": [_answer(["r1"], "Кабель ВВГнг(А)-3х4", quantity=99.0)]}])

    result = table_positions(table, _ctx(), llm)

    assert len(result.positions) == 1
    assert result.positions[0].quantity is None
    assert result.positions[0].confidence == pytest.approx(0.5)


def test_unknown_row_ids_dropped() -> None:
    """Позиция со строками вне пакета отброшена с предупреждением."""
    table = _unclean([["Шкаф ЩРН-1", "по месту", "", ""]])
    llm = FakeLLM([{"rows": [_answer(["r7"], "Шкаф ЩРН-1")]}])

    result = table_positions(table, _ctx(), llm)

    assert result.positions == []
    assert any("отсутствуют в таблице" in warning for warning in result.warnings)


def test_long_table_batches_with_overlap(monkeypatch: pytest.MonkeyPatch) -> None:
    """Длинная таблица делится на пакеты с перекрытием в 2 строки, без дублей."""
    monkeypatch.setattr(pdf_spec, "_MAX_CHARS", 250)
    rows = [[f"Изделие монтажное номер {index}", "по месту", "шт", ""] for index in range(1, 13)]
    table = _unclean(rows)

    class EchoLLM(FakeLLM):
        """Отвечает позицией на каждую строку пакета."""

        def extract_json(self, system: str, user: str, schema: dict, model_cls: type) -> Any:
            self.calls += 1
            self.users.append(user)
            answers = [
                _answer([f"r{number}"], f"Изделие монтажное номер {number}")
                for number in re.findall(r"^r(\d+): ", user, re.MULTILINE)
            ]
            return model_cls.model_validate({"rows": answers})

    llm = EchoLLM()
    result = table_positions(table, _ctx(), llm)

    batches = [re.findall(r"^r(\d+): ", user, re.MULTILINE) for user in llm.users]
    assert len(batches) >= 3
    for previous, current in zip(batches, batches[1:], strict=False):
        assert current[:2] == previous[-2:]
    names = [position.name for position in result.positions]
    assert len(names) == 12
    assert len(names) == len(set(names))
    assert result.llm_calls == len(batches)


def test_llm_unavailable_falls_back_to_rules() -> None:
    """Недоступная модель: таблица разобрана правилами с уверенностью 0.4."""
    table = _unclean([["Шкаф ЩРН-1", "по месту", "шт", ""]])
    llm = FakeLLM(error=LLMUnavailable("нет ключа"))

    result = table_positions(table, _ctx(), llm)

    assert len(result.positions) == 1
    assert result.positions[0].confidence == pytest.approx(0.4)
    assert result.positions[0].note == "по месту"
    assert any("LLM недоступен" in warning for warning in result.warnings)
    assert result.llm_calls == 1


def test_clean_table_makes_no_llm_calls() -> None:
    """Чистая таблица разбирается правилами, модель не вызывается."""
    table = _unclean([["Шкаф ЩРН-1", "2", "шт", ""], ["Шкаф ЩРН-2", "1", "шт", ""]])
    llm = FakeLLM([{"rows": []}])

    result = table_positions(table, _ctx(), llm)

    assert llm.calls == 0
    assert len(result.positions) == 2
    assert result.positions[0].confidence == pytest.approx(0.6)


def test_unclean_table_without_llm() -> None:
    """Нечистая таблица без модели даёт позиции правилами с уверенностью 0.4."""
    table = _unclean([["Шкаф ЩРН-1", "по месту", "шт", ""]])

    result = table_positions(table, _ctx(), None)

    assert len(result.positions) == 1
    assert result.positions[0].confidence == pytest.approx(0.4)
    assert result.positions[0].quantity is None
