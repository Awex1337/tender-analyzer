"""Тесты переноса правок пользователя на заново собранный перечень."""

from __future__ import annotations

import json
from pathlib import Path

from tender.edits import (
    Edits,
    RowEdit,
    final_positions,
    load_edits,
    open_edits,
    position_key,
    result_version,
    save_edits,
    set_row,
    transfer_edits,
    transfer_saved,
)
from tender.schema import Position, PositionList, SourceRef, save_positions


def make_position(name: str, row: int, quantity: float = 1.0) -> Position:
    """Позиция с единственным источником, различающимся номером строки."""
    return Position(
        name=name,
        quantity=quantity,
        unit="шт",
        sources=[SourceRef(file="ТЗ.docx", table=1, row=row)],
    )


def make_work(wd: Path, positions: list[Position]) -> None:
    """Записать ``result.json`` с указанными позициями."""
    save_positions(
        wd / "result.json",
        PositionList(tender="Тест", origin="pipeline", positions=positions),
    )


def test_position_key_uses_first_source() -> None:
    """Ключ включает поля первого источника."""
    position = make_position("Кабель", 7, 12.0)
    assert position_key(position) == ("Кабель", None, 12.0, "шт", "ТЗ.docx", None, None, 1, 7)


def test_position_key_without_sources() -> None:
    """Без источников поля источника равны ``None``."""
    key = position_key(Position(name="Балка", quantity=2.0, unit="т"))
    assert key == ("Балка", None, 2.0, "т", None, None, None, None, None)


def test_shuffled_list_keeps_all_corrections() -> None:
    """Правки переживают перестановку строк и ничего не теряют."""
    positions = [make_position(f"Позиция {n}", n) for n in range(1, 6)]
    edits = Edits(base="старая-версия")
    for index in (0, 2, 4):
        after = positions[index].model_copy(deep=True)
        after.note = "правка"
        edits = set_row(edits, index, positions[index], after=after)

    shuffled = [positions[3], positions[0], positions[4], positions[1], positions[2]]
    transferred, lost = transfer_edits(edits, shuffled, "новая-версия")

    assert lost == []
    assert len(transferred.rows) == 3
    assert transferred.base == "новая-версия"
    assert [row.index for row in transferred.rows] == sorted(row.index for row in transferred.rows)

    kept, rejected = final_positions(shuffled, transferred)
    assert len(kept) == len(shuffled)
    assert rejected == []
    assert {position_key(p) for p in kept} == {position_key(p) for p in positions}
    assert sum(1 for p in kept if p.note == "правка") == 3


def test_missing_and_changed_positions_are_lost() -> None:
    """Исчезнувшая позиция и позиция с другим количеством уходят в потерянные."""
    old = [make_position("Кабель", 1), make_position("Лоток", 2), make_position("Труба", 3)]
    new = [make_position("Кабель", 1), make_position("Лоток", 2, quantity=99.0)]

    edits = Edits(base="старая-версия")
    for index, position in enumerate(old):
        edits = set_row(edits, index, position, checked=True)

    transferred, lost = transfer_edits(edits, new, "новая-версия")

    assert [row.index for row in transferred.rows] == [0]
    assert [row.before.name for row in lost] == ["Лоток", "Труба"]


def test_identical_positions_are_lost() -> None:
    """Две одинаковые позиции в новом списке делают правку неоднозначной."""
    old = [make_position("Кабель", 1)]
    new = [make_position("Кабель", 1), make_position("Кабель", 1)]

    edits = set_row(Edits(base="старая-версия"), 0, old[0], checked=True)
    transferred, lost = transfer_edits(edits, new, "новая-версия")

    assert transferred.rows == []
    assert [row.before.name for row in lost] == ["Кабель"]


def test_positions_without_sources_transfer() -> None:
    """Позиции без источников тоже переносятся."""
    old = [Position(name="Балка", quantity=2.0, unit="т")]
    new = [Position(name="Балка", quantity=2.0, unit="т")]

    edits = set_row(Edits(base="старая-версия"), 0, old[0], deleted=True)
    transferred, lost = transfer_edits(edits, new, "новая-версия")

    assert lost == []
    assert len(transferred.rows) == 1
    kept, rejected = final_positions(new, transferred)
    assert kept == []
    assert [item.reason for item in rejected] == ["удалено пользователем"]


def test_added_positions_are_kept() -> None:
    """Добавленные вручную позиции сохраняются при переносе."""
    old = [make_position("Кабель", 1)]
    new = [make_position("Кабель", 1)]
    extra = make_position("Своя позиция", 100)

    edits = Edits(base="старая-версия", added=[extra])
    edits = set_row(edits, 0, old[0], checked=True)
    transferred, lost = transfer_edits(edits, new, "новая-версия")

    assert lost == []
    assert [p.name for p in transferred.added] == ["Своя позиция"]


def test_transfer_saved_writes_copy_and_lost(tmp_path: Path) -> None:
    """Старая копия и ``edits_lost.json`` создаются, правки больше не устарели."""
    wd = tmp_path / "work"
    wd.mkdir()
    old = [make_position("Кабель", 1), make_position("Лоток", 2)]
    make_work(wd, old)

    edits = Edits(base="старая-версия")
    for index, position in enumerate(old):
        edits = set_row(edits, index, position, checked=True)
    save_edits(wd / "edits.json", edits)

    new = [make_position("Кабель", 1), make_position("Лоток", 2, quantity=99.0)]
    make_work(wd, new)

    lost = transfer_saved(wd)

    assert [row.before.name for row in lost] == ["Лоток"]
    assert (wd / f"edits.{edits.base[:8]}.json").exists()

    payload = json.loads((wd / "edits_lost.json").read_text(encoding="utf-8"))
    assert [row["before"]["name"] for row in payload] == ["Лоток"]

    saved = load_edits(wd / "edits.json")
    assert saved is not None
    assert saved.base == result_version(wd / "result.json")
    assert [row.index for row in saved.rows] == [0]
    assert open_edits(wd)[2] is False


def test_second_transfer_saved_is_noop(tmp_path: Path) -> None:
    """Повторный вызов ничего не переносит."""
    wd = tmp_path / "work"
    wd.mkdir()
    positions = [make_position("Кабель", 1)]
    make_work(wd, positions)

    edits = set_row(Edits(base="старая-версия"), 0, positions[0], checked=True)
    save_edits(wd / "edits.json", edits)
    make_work(wd, positions)

    assert transfer_saved(wd) == []
    assert transfer_saved(wd) == []
    assert not (wd / "edits_lost.json").exists()
    assert open_edits(wd)[2] is False
