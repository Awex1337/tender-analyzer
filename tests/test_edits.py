"""Тесты ручных правок собранного перечня (``tender.edits``)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tender.edits import (
    DELETED_REASON,
    AddedPosition,
    Edits,
    RowEdit,
    applied,
    delete_rows,
    final_positions,
    insert_position,
    load_edits,
    open_edits,
    result_version,
    save_edits,
    set_row,
)
from tender.review import needs_check
from tender.schema import Position, PositionList, SourceRef, save_positions


def make_position(name: str = "Балка", quantity: float | None = 3.0) -> Position:
    """Синтетическая позиция с источником."""
    return Position(
        name=name,
        quantity=quantity,
        unit="т",
        sources=[SourceRef(file="ВОР.xlsx", sheet="Мат", page=1, row=2)],
        confidence=0.5,
        qty_conflict=True,
        flags=["ocr"],
    )


def write_result(wd: Path, positions: list[Position]) -> Path:
    """Записать ``result.json`` и вернуть путь к нему."""
    path = wd / "result.json"
    save_positions(path, PositionList(tender="Т", origin="pipeline", positions=positions))
    return path


def test_change_keeps_one_record_with_last_value() -> None:
    """Две правки одной строки — одна запись с последним значением."""
    before = make_position()
    edits = Edits(base="abc")
    edits = set_row(edits, 0, before, after=make_position("Балка Б1"))
    edits = set_row(edits, 0, before, after=make_position("Балка Б2"))
    assert len(edits.rows) == 1
    assert edits.rows[0].index == 0
    assert edits.rows[0].after is not None
    assert edits.rows[0].after.name == "Балка Б2"


def test_after_equal_before_removes_record() -> None:
    """Возврат к исходному значению убирает запись."""
    before = make_position()
    edits = Edits(base="abc")
    edits = set_row(edits, 1, before, after=make_position("Другая"))
    edits = set_row(edits, 1, before, after=before.model_copy(deep=True))
    assert edits.rows == []


def test_rows_stay_sorted() -> None:
    """Записи остаются отсортированными по индексу."""
    before = make_position()
    edits = Edits(base="abc")
    edits = set_row(edits, 5, before, after=make_position("Балка Б5"))
    edits = set_row(edits, 2, before, after=make_position("Балка Б2"))
    edits = set_row(edits, 9, before, after=make_position("Балка Б9"))
    assert [row.index for row in edits.rows] == [2, 5, 9]


def test_checked_row_no_longer_needs_check() -> None:
    """Галочка снимает все признаки спорности."""
    positions = [make_position("А", quantity=2.0)]
    edits = set_row(Edits(base="abc"), 0, positions[0], checked=True)
    kept, rejected = final_positions(positions, edits)
    assert rejected == []
    assert len(kept) == 1
    assert needs_check(kept[0]) is False
    assert kept[0].qty_conflict is False
    assert kept[0].flags == []
    assert kept[0].confidence == 1.0


def test_checked_row_without_quantity_still_needs_check() -> None:
    """Строка без количества остаётся спорной даже с галочкой."""
    positions = [make_position("А", quantity=None)]
    edits = set_row(Edits(base="abc"), 0, positions[0], checked=True)
    kept, _ = final_positions(positions, edits)
    assert needs_check(kept[0]) is True
    assert kept[0].quantity is None


def test_delete_and_undo() -> None:
    """Удаление строки и отмена удаления."""
    positions = [make_position("А"), make_position("Б")]
    edits = set_row(Edits(base="abc"), 0, positions[0], deleted=True)
    kept, rejected = final_positions(positions, edits)
    assert [item.position.name for item in rejected] == ["А"]
    assert rejected[0].reason == DELETED_REASON
    assert [item.name for item in kept] == ["Б"]

    edits = set_row(edits, 0, positions[0], deleted=False)
    assert edits.rows == []
    kept, rejected = final_positions(positions, edits)
    assert rejected == []
    assert [item.name for item in kept] == ["А", "Б"]


def test_added_positions_go_last() -> None:
    """Добавленные позиции ставятся в конец списка."""
    positions = [make_position("А")]
    extra = make_position("Добавлено")
    edits = Edits(base="abc", added=[extra])
    kept, rejected = final_positions(positions, edits)
    assert rejected == []
    assert [item.name for item in kept] == ["А", "Добавлено"]


def test_arguments_are_not_mutated() -> None:
    """Аргументы функций остаются без изменений."""
    positions = [make_position("А", quantity=2.0)]
    original = positions[0].model_copy(deep=True)
    edits = Edits(base="abc")
    edits = set_row(edits, 0, positions[0], after=make_position("Изменено"), checked=True)
    assert positions[0] == original
    assert edits.rows[0].before == original

    kept, rejected = final_positions(positions, edits)
    assert positions[0] == original
    assert kept[0] != original
    assert kept[0].name == "Изменено"
    assert rejected == []

    row = RowEdit(index=0, before=original, after=make_position("Изменено"), checked=True)
    result = applied(original, row)
    assert row.after is not None
    assert row.after.name == "Изменено"
    assert result.name == "Изменено"
    assert result.confidence == 1.0


def test_save_load_round_trip(tmp_path: Path) -> None:
    """Сохранённые правки читаются обратно без потерь."""
    before = make_position("А")
    edits = set_row(Edits(base="abc"), 0, before, after=make_position("Б"), checked=True)
    edits.added.append(AddedPosition.of(make_position("В"), after_row=0))
    path = tmp_path / "edits.json"
    save_edits(path, edits)
    assert not path.with_name(path.name + ".tmp").exists()
    loaded = load_edits(path)
    assert loaded is not None
    assert loaded == edits
    assert load_edits(tmp_path / "missing.json") is None


def test_result_version_depends_on_content(tmp_path: Path) -> None:
    """Хеш меняется вместе с содержимым ``result.json``."""
    path = write_result(tmp_path, [make_position("А")])
    first = result_version(path)
    write_result(tmp_path, [make_position("Б")])
    assert result_version(path) != first


def test_open_edits_without_file_is_not_stale(tmp_path: Path) -> None:
    """Без файла правок список пуст и не устарел."""
    positions = [make_position("А")]
    write_result(tmp_path, positions)
    opened, edits, stale = open_edits(tmp_path)
    assert [item.name for item in opened] == ["А"]
    assert edits.rows == []
    assert edits.added == []
    assert stale is False
    assert edits.base == result_version(tmp_path / "result.json")


def test_open_edits_after_rewrite_is_stale(tmp_path: Path) -> None:
    """После перезаписи ``result.json`` правки считаются устаревшими."""
    positions = [make_position("А")]
    write_result(tmp_path, positions)
    save_edits(tmp_path / "edits.json", Edits(base=result_version(tmp_path / "result.json")))
    _, edits, stale = open_edits(tmp_path)
    assert stale is False

    write_result(tmp_path, [make_position("Б")])
    opened, edits, stale = open_edits(tmp_path)
    assert stale is True
    assert edits.base != result_version(tmp_path / "result.json")
    assert [item.name for item in opened] == ["Б"]


def test_result_json_is_never_written(tmp_path: Path) -> None:
    """Сохранение правок не трогает ``result.json``."""
    positions = [make_position("А")]
    path = write_result(tmp_path, positions)
    before = path.read_bytes()
    edits = set_row(Edits(base=result_version(path)), 0, positions[0], checked=True)
    save_edits(tmp_path / "edits.json", edits)
    assert path.read_bytes() == before
    assert json.loads(path.read_text(encoding="utf-8"))["positions"][0]["name"] == "А"


@pytest.mark.parametrize("quantity", [2.0, None])
def test_check_mark_matrix(quantity: float | None) -> None:
    """Галочка снимает проверку только когда количество указано."""
    position = Position(name="А", quantity=quantity, qty_conflict=True, flags=["ocr"], confidence=0.5)
    edits = set_row(Edits(base="abc"), 0, position, checked=True)
    kept, _ = final_positions([position], edits)
    assert needs_check(kept[0]) is (quantity is None)


def test_insert_position_places() -> None:
    """Вставка выше и ниже собранной и добавленной строки, перед первой и в конец."""
    positions = [make_position(name) for name in "АБ"]
    edits = Edits(base="x")

    def order(value: Edits) -> str:
        return "".join(item.name for item in final_positions(positions, value)[0])

    edits, _ = insert_position(edits, make_position("1"), index=0)
    edits, _ = insert_position(edits, make_position("2"), index=0)
    assert order(edits) == "А21Б"
    edits, number = insert_position(edits, make_position("3"), index=1, above=True)
    assert order(edits) == "А213Б"
    edits, number = insert_position(edits, make_position("4"), added_no=number, above=True)
    assert order(edits) == "А2143Б"
    edits, _ = insert_position(edits, make_position("5"), added_no=number)
    assert order(edits) == "А21453Б"
    edits, _ = insert_position(edits, make_position("6"), index=0, above=True)
    edits, _ = insert_position(edits, make_position("7"))
    assert order(edits) == "6А21453Б7"


def test_place_survives_deleted_neighbour() -> None:
    """Соседнюю строку удалили: вставленная остаётся на своём месте."""
    positions = [make_position(name) for name in "АБВ"]
    edits, _ = insert_position(Edits(base="x"), make_position("+"), index=1)
    edits = delete_rows(edits, positions, [1], [])
    kept, rejected = final_positions(positions, edits)
    assert [item.name for item in kept] == ["А", "+", "В"]
    assert [item.position.name for item in rejected] == ["Б"]


def test_delete_rows_rejects_unknown_numbers() -> None:
    """Номера не из перечня — ошибка, а не тихий пропуск."""
    with pytest.raises(ValueError, match="уже нет"):
        delete_rows(Edits(base="x"), [make_position()], [1], [])
    with pytest.raises(ValueError, match="уже нет"):
        delete_rows(Edits(base="x"), [make_position()], [], [0])


def test_old_edits_file_is_read() -> None:
    """Правки прежней версии, без места строки, встают в конец."""
    position = make_position("Старая")
    edits = Edits.model_validate({"base": "x", "added": [position.model_dump(mode="json")]})
    kept, _ = final_positions([make_position("А")], edits)
    assert [item.name for item in kept] == ["А", "Старая"]
    assert kept[1] == position
