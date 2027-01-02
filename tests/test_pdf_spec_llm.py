"""Разбор нечистых таблиц спецификации через LLM."""

from __future__ import annotations

import re
from typing import Any

import pytest

from tender.extract import pdf_spec
from tender.extract.pdf_spec import TableContext, table_positions
from tender.llm.client import LLMResponseError, LLMUnavailable, PromptTooLarge
from tender.schema import QTY_MIXED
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


class PacketLLM:
    """Последовательность ответов и отказов, с записью границ пакетов."""

    def __init__(self, *steps):
        self.steps = iter(steps)
        self.batches = []

    def extract_json(self, system, user, schema, model_cls):
        self.batches.append([int(n) for n in re.findall(r"^r(\d+): ", user, re.MULTILINE)])
        step = next(self.steps)
        if isinstance(step, Exception):
            raise step
        return model_cls(rows=step)


def _parts(monkeypatch, table, dynamic, *steps):
    # Ровно четыре строки в пакете, включая две повторные.
    if dynamic:
        return PacketLLM(PromptTooLarge("length"), *steps)
    rows = list(enumerate(table.rows, 1))
    limit = max(len(pdf_spec._format_rows(table.header, rows[i:i + 4]))
                for i in range(0, len(rows) - 3, 2))
    monkeypatch.setattr(pdf_spec, "_MAX_CHARS", limit)
    return PacketLLM(*steps)


def _items(n=6):
    return [[f"Крепление {i}", "по месту", "шт", ""] for i in range(1, n + 1)]


def _pump(*ids, qty=None, unit="шт"):
    return _answer([f"r{i}" for i in ids], "Электронасос", quantity=qty, unit=unit)


@pytest.mark.parametrize("dynamic", [False, True])
@pytest.mark.parametrize("error", [LLMResponseError("503"), LLMUnavailable("timeout"), PromptTooLarge("length")])
def test_failure_after_multiline_position(monkeypatch, dynamic, error):
    rows = _items()
    rows[:2] = [["Электронасос", "", "", ""], ["", "12", "шт", ""]]
    table = _unclean(rows)
    # Первая часть дала также одну позицию из перекрытия. Вторую нужно добрать правилами.
    first = [_pump(1, 2, qty=12), _answer(["r3"], "Крепление 3")]
    failures = [error] * (3 if isinstance(error, PromptTooLarge) else 1)
    llm = _parts(monkeypatch, table, dynamic, first, *failures)
    result = table_positions(table, _ctx(), llm)
    assert llm.batches[int(dynamic):][:2] == [[1, 2, 3, 4], [3, 4, 5, 6]]
    assert result.llm_calls == len(llm.batches) == int(dynamic) + 1 + len(failures)
    assert [p.sources[0].row for p in result.positions] == [1, 3, 4, 5, 6]
    assert [p.confidence for p in result.positions] == [0.7, 0.7, 0.4, 0.4, 0.4]
    pump = result.positions[0]
    assert (pump.name, pump.quantity, pump.unit) == ("Электронасос", 12, "шт")
    assert result.used == set(range(1, 7)) and not result.headings
    assert result.dropped == 0
    assert all(str(error) in w for w in result.warnings) and result.warnings


@pytest.mark.parametrize("failed", [0, 1, 2])
def test_failed_packet_keeps_other_packets_and_row_numbers(monkeypatch, failed):
    table = _unclean(_items(8))
    steps = [[_answer([f"r{i}"], f"Крепление {i}") for i in range(start, start + 4)]
             for start in [1, 3, 5]]
    steps[failed] = LLMResponseError("503")
    llm = _parts(monkeypatch, table, False, *steps)
    result = table_positions(table, _ctx(), llm)
    assert result.llm_calls == 3 and len(result.warnings) == 1
    assert [p.sources[0].row for p in result.positions] == list(range(1, 9))
    assert result.used == set(range(1, 9)) and result.dropped == 0
    remaining = [{1, 2}, set(), {7, 8}][failed]
    assert {p.sources[0].row for p in result.positions if p.confidence == 0.4} == remaining


@pytest.mark.parametrize("dynamic", [False, True])
def test_quantity_across_packets_matches_whole_table(monkeypatch, dynamic):
    rows = _items()
    rows[3:5] = [["Электронасос", "", "", ""], ["", "12", "шт", ""]]
    table = _unclean(rows)
    complete = [_pump(4, 5, qty=12)]
    llm = _parts(monkeypatch, table, dynamic, [_pump(4)], complete)
    result = table_positions(table, _ctx(), llm)
    assert llm.batches[int(dynamic):] == [[1, 2, 3, 4], [3, 4, 5, 6]]
    monkeypatch.setattr(pdf_spec, "_MAX_CHARS", 12000)
    whole = table_positions(table, _ctx(), PacketLLM(complete))
    assert result.positions == whole.positions and result.used == whole.used == {4, 5}
    assert result.positions[0].quantity == 12 and result.positions[0].unit == "шт"
    assert not result.warnings


@pytest.mark.parametrize("neighbor", ["Электронасос", "Электронасос малый"])
def test_overlapping_answer_cannot_borrow_neighbor(monkeypatch, neighbor):
    rows = _items()
    rows[3:5] = [["Электронасос", "", "", ""], [neighbor, "12", "м", ""]]
    table = _unclean(rows)
    second = [_pump(4, 5, qty=12, unit="м"), _answer(["r5"], neighbor, quantity=12, unit="м")]
    llm = _parts(monkeypatch, table, True, [_pump(4)], second)
    result = table_positions(table, _ctx(), llm)
    assert [(p.sources[0].row, p.quantity, p.unit) for p in result.positions] == [
        (4, None, None), (5, 12, "м")]


@pytest.mark.parametrize("first,second,expected", [(12, 99, 12), (None, 99, None), (None, 12, 12)])
def test_overlap_checks_quantity_and_unit_again(monkeypatch, first, second, expected):
    rows = _items()
    rows[3] = ["Электронасос", "12", "шт", ""]
    table = _unclean(rows)
    llm = _parts(monkeypatch, table, False, [_pump(4, qty=first)], [_pump(4, qty=second, unit="кг")])
    result = table_positions(table, _ctx(), llm)
    assert [(p.quantity, p.unit) for p in result.positions] == [(expected, "шт")]
    assert result.used == {4}


@pytest.mark.parametrize("mixed", [False, True])
def test_overlap_preserves_ambiguity(monkeypatch, mixed):
    rows = _items()
    rows[2:5] = [["", "7 / 9" if mixed else "7", "шт", ""],
                 ["Электронасос", "", "", ""], ["", "12", "шт", ""]]
    table = _unclean(rows)
    if mixed:
        table.mixed_qty = {2}
    llm = _parts(monkeypatch, table, True, [_pump(3, 4, qty=7)], [_pump(4, 5, qty=12)])
    result = table_positions(table, _ctx(), llm)
    assert len(result.positions) == 1
    pump = result.positions[0]
    assert pump.quantity is None and QTY_MIXED in pump.flags
    assert result.warnings and ("7 / 9" if mixed else "7") in pump.note
    assert result.used == {3, 4, 5}


@pytest.mark.parametrize("failed", [0, 1, 2])
def test_nested_split_failure(monkeypatch, failed):
    table = _unclean(_items(8))
    # 1–8 → 1–5 и 4–8. Первая часть повторно делится на 1–3 и 2–5.
    batches = [[1, 2, 3], [2, 3, 4, 5], [4, 5, 6, 7, 8]]
    steps = [[_answer([f"r{i}"], f"Крепление {i}") for i in batch] for batch in batches]
    steps[failed] = LLMResponseError("503")
    llm = _parts(monkeypatch, table, True, PromptTooLarge("length"), *steps)
    result = table_positions(table, _ctx(), llm)
    assert llm.batches[2:] == batches
    assert result.llm_calls == 5 and len(result.warnings) == 1
    assert [p.sources[0].row for p in result.positions] == list(range(1, 9))
    assert {p.sources[0].row for p in result.positions if p.confidence == 0.4} == [
        {1}, set(), {6, 7, 8}][failed]


def test_timeout_keeps_warnings_and_stops_pending_packets(monkeypatch):
    table = _unclean(_items(8))
    table.rows[6] = ["", "17", "шт", ""]
    llm = _parts(monkeypatch, table, False, [
        _answer(["r1"], "Вымышленный двигатель"),
        _answer(["r2"], "Крепление 2"),
    ], LLMUnavailable("timeout"))
    result = table_positions(table, _ctx(), llm)
    assert result.llm_calls == len(llm.batches) == 2
    assert [p.sources[0].row for p in result.positions] == [1, 2, 3, 4, 5, 6, 8]
    assert result.positions[1].confidence == 0.7
    assert result.dropped == 2 and len(result.warnings) == 3
    assert "не найдено" in result.warnings[0]
    assert "timeout" in result.warnings[1]
    assert "строка 7" in result.warnings[2]


def test_overlap_cannot_take_rows_owned_by_two_items(monkeypatch):
    table = _unclean(_items())
    table.rows[2:4] = [["Электронасос", "", "шт", ""], ["Электронасос", "7", "шт", ""]]
    llm = _parts(monkeypatch, table, True, [_pump(3), _pump(4, qty=7)], [_pump(3, 4, qty=7)])
    result = table_positions(table, _ctx(), llm)
    assert [(p.sources[0].row, p.quantity) for p in result.positions] == [(3, None), (4, 7)]
    assert result.used == {3, 4}


def test_quantity_of_another_numbered_item_is_not_a_continuation(monkeypatch):
    table = _unclean(_items())
    table.roles["pos"] = 3
    table.rows[3:5] = [["Электронасос", "", "шт", "1"], ["", "12", "шт", "2"]]
    llm = _parts(monkeypatch, table, True, [_pump(4)], [_pump(4, 5, qty=12)])
    result = table_positions(table, _ctx(), llm)
    assert [p.quantity for p in result.positions] == [None]
    assert result.used == {4}


def test_new_conflict_does_not_disappear_on_next_overlap():
    table = _unclean(_items())
    table.rows[2:4] = [["Электронасос", "7", "шт", ""], ["", "12", "шт", ""]]
    # После двух делений части 1–3, 2–4 и 3–6 видят одну строку с названием.
    llm = PacketLLM(PromptTooLarge(), PromptTooLarge(), [_pump(3, qty=7)],
                    [_pump(3, 4, qty=12)], [_pump(3, qty=7)])
    result = table_positions(table, _ctx(), llm)
    assert len(result.positions) == 1 and result.used == {3, 4}
    pump = result.positions[0]
    assert pump.quantity is None and pump.flags == [QTY_MIXED]
    assert "7" in pump.note and "12" in pump.note
    assert any("границе пакетов" in w for w in result.warnings)


def _cable(*ids, qty=None, unit=None):
    return _answer([f"r{i}" for i in ids], "Кабель силовой", quantity=qty, unit=unit)


@pytest.mark.parametrize("dynamic", [False, True])
def test_cable_quantity_keeps_its_own_unit(monkeypatch, dynamic):
    table = _unclean(_items())
    table.rows[3:5] = [["Кабель силовой", "", "шт", ""], ["", "12", "м", ""]]
    complete = [_cable(4, 5, qty=12, unit="м")]
    whole = table_positions(table, _ctx(), PacketLLM(complete))
    client = _parts(monkeypatch, table, dynamic, [_cable(4, unit="шт")], complete)
    result = table_positions(table, _ctx(), client)
    assert client.batches[int(dynamic):] == [[1, 2, 3, 4], [3, 4, 5, 6]]
    assert [(p.quantity, p.unit) for p in result.positions] == [(12, "м")]
    assert result.positions == whole.positions and result.used == {4, 5}


@pytest.mark.parametrize("dynamic", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("partial,full,expected", [
    ("м.", "м", "м"), ("м", None, "м"), (None, "м", "м"),
    (None, None, None), ("шт", "м", "м"), ("кг", "м", "м"),
])
def test_pdf_unit_order_and_missing_values(monkeypatch, dynamic, reverse, partial, full, expected):
    table = _unclean(_items())
    table.rows[2:4] = [["Кабель силовой", "", "шт" if partial == "шт" else "м", ""],
                       ["", "12", "м", ""]]
    steps = [[_cable(3, unit=partial)], [_cable(3, 4, qty=12, unit=full)]]
    if reverse:
        steps.reverse()
    result = table_positions(table, _ctx(), _parts(monkeypatch, table, dynamic, *steps))
    assert [(p.quantity, p.unit) for p in result.positions] == [(12, expected)]
    assert result.used == {3, 4} and not result.warnings


@pytest.mark.parametrize("dynamic", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
def test_ambiguous_units_require_review(monkeypatch, dynamic, reverse):
    from tender.assemble.units import finish_units

    table = _unclean(_items())
    table.rows[2:4] = [["Кабель силовой", "", "шт", ""], ["", "12 м", "шт", ""]]
    steps = [[_cable(3, unit="шт")], [_cable(3, 4, qty=12, unit="м")]]
    if reverse:
        steps.reverse()
    result = table_positions(table, _ctx(), _parts(monkeypatch, table, dynamic, *steps))
    assert result.used == {3, 4}
    position, = result.positions
    assert (position.quantity, position.unit) == (12, None)
    assert "шт" in position.note and "м" in position.note
    assert "12 м" in position.sources[0].snippet
    assert len(result.warnings) == 1 and "единиц" in result.warnings[0]
    finish_units([position])
    assert position.unit is None and "unit_default" not in position.flags


def test_repeated_overlap_keeps_unit_warning_through_assembly():
    from tender.assemble.merge import Item, build_positions
    from tender.assemble.units import finish_units

    table = _unclean(_items())
    table.rows[2:4] = [["Кабель силовой", "", "шт", ""], ["", "12 м", "шт", ""]]
    llm = PacketLLM(PromptTooLarge(), PromptTooLarge(), [_cable(3, unit="шт")],
                    [_cable(3, 4, qty=12, unit="м")], [_cable(3, 4, qty=12, unit="шт")])
    result = table_positions(table, _ctx(), llm)
    assert len(result.warnings) == 1 and result.used == {3, 4}
    position, = result.positions
    assert position.flags == ["pdf_unit_conflict"]
    neighbor = position.model_copy(update={"flags": [], "unit": "шт", "quantity": 3, "note": None})
    neighbor.sources = [position.sources[0].model_copy(update={"row": 6, "snippet": "Кабель силовой | 3 | шт"})]
    for rows in ([position, neighbor], [neighbor, position]):
        item = Item(members=[rows[0]], rows=[rows])
        assembled = finish_units(build_positions(item))
        conflict, = [p for p in assembled if p.quantity == 12]
        other, = [p for p in assembled if p.quantity == 3]
        assert conflict.unit is None and conflict.flags == ["pdf_unit_conflict"]
        assert other.unit == "шт" and not other.flags


@pytest.mark.parametrize("full_unit", [None, "кг", "шт"])
def test_missing_or_unconfirmed_unit_cannot_borrow_pieces(monkeypatch, full_unit):
    table = _unclean(_items())
    table.rows[3:5] = [["Кабель силовой", "", "шт", ""], ["", "12", "м", ""]]
    llm = _parts(monkeypatch, table, True, [_cable(4, unit="шт")],
                 [_cable(4, 5, qty=12, unit=full_unit)])
    result = table_positions(table, _ctx(), llm)
    position, = result.positions
    assert (position.quantity, position.unit) == (12, None)
    assert "pdf_unit_conflict" in position.flags and len(result.warnings) == 1


def test_same_unit_with_different_scale_is_not_relabelled(monkeypatch):
    table = _unclean(_items())
    table.rows[3:5] = [["Кабель силовой", "", "км", ""], ["", "12", "м", ""]]
    llm = _parts(monkeypatch, table, False, [_cable(4, unit="км")], [_cable(4, 5, qty=12, unit="м")])
    result = table_positions(table, _ctx(), llm)
    assert [(p.quantity, p.unit) for p in result.positions] == [(12, "м")]
