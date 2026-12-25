"""Тесты переноса правок пользователя на заново собранный перечень."""

from __future__ import annotations

import json
from pathlib import Path

from tender.edits import (
    AddedPosition,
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
from tender.schema import Category, Position, PositionList, SourceRef, save_positions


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
    """Ключ включает поля первого источника и часть перечня."""
    position = make_position("Кабель", 7, 12.0)
    assert position_key(position) == ("Кабель", None, 12.0, "шт", "ТЗ.docx", None, None, 1, 7, None)


def test_position_key_without_sources() -> None:
    """Без источников поля источника и части равны ``None``."""
    key = position_key(Position(name="Балка", quantity=2.0, unit="т"))
    assert key == ("Балка", None, 2.0, "т", None, None, None, None, None, None)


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

    edits = Edits(base=result_version(wd / "result.json"))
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

    edits = set_row(Edits(base=result_version(wd / "result.json")), 0, positions[0], checked=True)
    save_edits(wd / "edits.json", edits)
    make_work(wd, [make_position("Новая", 2), *positions])

    assert transfer_saved(wd) == []
    assert transfer_saved(wd) == []
    assert not (wd / "edits_lost.json").exists()
    assert open_edits(wd)[2] is False


def test_a8_delta_new_evidence_and_manual_row(tmp_path):
    old = make_position("Труба", 1)
    duplicate = make_position("Труба", 2)
    make_work(tmp_path, [old, duplicate])
    edits = Edits(base=result_version(tmp_path / "result.json"), added=[Position(name="Вручную")])
    edits = set_row(edits, 0, old, after=old.model_copy(update={"mark": "М"}), checked=True)
    edits = set_row(edits, 1, duplicate, deleted=True)
    save_edits(tmp_path / "edits.json", edits)
    new = old.model_copy(deep=True)
    new.sources.append(SourceRef(file="Б.pdf", page=5))
    new.qty_conflict = True
    new.flags = ["ocr"]
    new.confidence = 0.42
    new.quantity_by_source = {"А": "1", "Б": "3"}
    new.note = "Новые сведения"
    make_work(tmp_path, [duplicate, new])
    assert [r.index for r in transfer_saved(tmp_path)] == [0]
    assert transfer_saved(tmp_path) == []
    positions, saved, stale = open_edits(tmp_path)
    kept, rejected = final_positions(positions, saved)
    assert not stale and not saved.rows[1].checked
    assert kept == [new.model_copy(update={"mark": "М"}), Position(name="Вручную")]
    assert [r.position for r in rejected] == [duplicate]


def test_a8_old_duplicate_without_edit(tmp_path):
    p = make_position("Труба", 1)
    make_work(tmp_path, [p, p])
    edits = set_row(Edits(base=result_version(tmp_path / "result.json")), 0, p, deleted=True)
    save_edits(tmp_path / "edits.json", edits)
    make_work(tmp_path, [p])
    assert transfer_saved(tmp_path) == edits.rows
    assert not open_edits(tmp_path)[1].rows


def test_a8_conflict_changed_deletion():
    p = make_position("Труба", 1)
    fresh = p.model_copy(update={"note": "Новое"})
    for action in ({"deleted": True}, {"after": p.model_copy(update={"note": "Вручную"})}):
        edits = set_row(Edits(base="old"), 0, p, **action)
        new, review = transfer_edits(edits, [fresh], "new", previous=[p])
        assert review == edits.rows and not new.rows


def test_a8_transfer_interrupted(tmp_path, monkeypatch):
    import pytest
    import os
    p = make_position("Труба", 1)
    make_work(tmp_path, [p])
    edits = set_row(Edits(base=result_version(tmp_path / "result.json")), 0, p, deleted=True)
    path = tmp_path / "edits.json"
    save_edits(path, edits)
    original = path.read_bytes()
    make_work(tmp_path, [])
    replace = os.replace

    def fail(src, dst):
        if dst == path:
            raise OSError("disk")
        replace(src, dst)

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError):
        transfer_saved(tmp_path)
    assert path.read_bytes() == original
    assert not (tmp_path / "edits_lost.json").exists()
    assert open_edits(tmp_path)[2]


def test_a8_stale_writer(tmp_path):
    import pytest
    p = make_position("Труба", 1)
    make_work(tmp_path, [p])
    _, first, _ = open_edits(tmp_path)
    _, second, _ = open_edits(tmp_path)
    path = tmp_path / "edits.json"
    save_edits(path, set_row(first, 0, p, checked=True))
    with pytest.raises(ValueError, match="изменились"):
        save_edits(path, set_row(second, 0, p, deleted=True))
    assert open_edits(tmp_path)[1].rows[0].checked


def test_added_rows_keep_place() -> None:
    """После новой сборки добавленные строки стоят у тех же соседей."""
    old = [make_position(name, row) for row, name in enumerate("АБВГ")]
    added = [
        AddedPosition(name="в конце"),
        AddedPosition(name="после В", after_row=2),
        AddedPosition(name="после Б", after_row=1),
        AddedPosition(name="первая", after_row=-1),
        AddedPosition(name="удалена", after_row=1, deleted=True),
    ]
    # Б исчезла, в начале и между В и Г появились новые строки.
    new = [make_position("Н", 10), old[0], old[2], make_position("М", 11), old[3]]
    edits, lost = transfer_edits(
        Edits(base="старая", added=added), new, "новая", previous=old
    )
    assert lost == []
    kept, rejected = final_positions(new, edits)
    assert [item.name for item in kept] == [
        "первая", "Н", "А", "после Б", "В", "после В", "М", "Г", "в конце",
    ]
    assert [item.position.name for item in rejected] == ["удалена"]


def test_added_row_place_from_next_neighbour() -> None:
    """Строк выше в новой сборке нет: место берётся по строке ниже, без соседей — конец."""
    old = [make_position(name, row) for row, name in enumerate("АБВ")]
    edits = Edits(base="старая", added=[AddedPosition(name="+", after_row=0)])
    new = [make_position("Н", 10), old[1], old[2]]
    moved, _ = transfer_edits(edits, new, "новая", previous=old)
    assert [item.name for item in final_positions(new, moved)[0]] == ["Н", "+", "Б", "В"]
    fresh = [make_position("Н", 10)]
    moved, _ = transfer_edits(edits, fresh, "новая", previous=old)
    assert [item.name for item in final_positions(fresh, moved)[0]] == ["Н", "+"]


def _both_parts() -> list[Position]:
    source = [SourceRef(file="a.pdf", page=1, table=1, row=2)]
    return [
        Position(name="Устройство подушки", quantity=3, unit="м3", category=category, sources=source)
        for category in (Category.MATERIAL, Category.WORK)
    ]


def test_row_in_two_parts_keeps_its_own_edits() -> None:
    """Строка стоит и в материалах, и в работах: правка каждой переносится отдельно."""
    old = _both_parts()
    edits = set_row(Edits(base="old"), 0, old[0], deleted=True)
    edits = set_row(edits, 1, old[1], after=old[1].model_copy(update={"quantity": 7}))
    moved, lost = transfer_edits(edits, [Position(name="Новая"), *_both_parts()], "new", previous=old)
    assert lost == []
    assert [(row.index, row.deleted) for row in moved.rows] == [(1, True), (2, False)]
    assert moved.rows[1].after.quantity == 7


def test_edit_follows_row_to_other_part() -> None:
    """Новая версия программы унесла строку в работы: исправленное количество идёт за ней."""
    supply, work = _both_parts()
    edits = set_row(Edits(base="old"), 0, supply, after=supply.model_copy(update={"quantity": 7}))
    moved, _ = transfer_edits(edits, [work], "new", previous=[supply])
    assert moved.rows[0].after.quantity == 7
    assert moved.rows[0].after.category is Category.WORK
