"""Тесты выгрузки перечня с правками пользователя и журнала ``feedback.jsonl``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from openpyxl import load_workbook

from tender import config
from tender.edits import AddedPosition, Edits, RowEdit, result_version, save_edits
from tender.schema import Category, Position, PositionList, save_positions


def make_position(name: str, quantity: float) -> Position:
    """Простая позиция-материал с количеством и единицей «шт»."""
    return Position(
        name=name,
        quantity=quantity,
        unit="шт",
        category=Category.MATERIAL,
    )


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Каталог работы с собранным перечнем из трёх позиций."""
    root = tmp_path / "data"
    monkeypatch.setattr(config, "data_dir", lambda: root)
    folder = config.work_dir("t")
    folder.mkdir(parents=True, exist_ok=True)
    save_positions(
        folder / "result.json",
        PositionList(
            tender="t",
            origin="pipeline",
            positions=[
                make_position("Балка", 10),
                make_position("Колонна", 5),
                make_position("Ферма", 2),
            ],
        ),
    )
    return folder


def make_edits(folder: Path) -> Edits:
    """Правки: количество первой позиции 77, вторая удалена, добавлена «Новая»."""
    positions = PositionList.model_validate_json(
        (folder / "result.json").read_text(encoding="utf-8")
    ).positions
    changed = positions[0].model_copy(deep=True)
    changed.quantity = 77
    return Edits(
        base=result_version(folder / "result.json"),
        rows=[
            RowEdit(index=0, before=positions[0], after=changed),
            RowEdit(index=1, before=positions[1], deleted=True),
        ],
        added=[make_position("Новая", 1)],
    )


def sheet_text(path: Path, sheet: str) -> str:
    """Весь текст листа книги ``path`` одной строкой."""
    book = load_workbook(path)
    return "\n".join(
        str(cell.value)
        for row in book[sheet].iter_rows()
        for cell in row
        if cell.value is not None
    )


def test_build_edited_xlsx_contains_corrections(work: Path) -> None:
    """Книга содержит исправленное количество и добавленную позицию."""
    save_edits(work / "edits.json", make_edits(work))
    data = __import__("tender.edited_export", fromlist=["build_edited_xlsx"]).build_edited_xlsx("t")

    out = work.parent / "out.xlsx"
    out.write_bytes(data)
    from tender.gold import load_gold

    names = load_gold(out, "t").positions
    assert any(position.name == "Балка" and position.quantity == 77 for position in names)
    assert any(position.name == "Новая" for position in names)
    assert all(position.name != "Колонна" for position in names)


def test_build_edited_xlsx_lists_deleted(work: Path) -> None:
    """Удалённая позиция попадает на лист «Отброшено» с причиной."""
    save_edits(work / "edits.json", make_edits(work))
    from tender.edited_export import build_edited_xlsx

    out = work.parent / "out.xlsx"
    out.write_bytes(build_edited_xlsx("t"))
    text = sheet_text(out, "Отброшено")
    assert "Колонна" in text
    assert "удалено пользователем" in text


def test_build_edited_xlsx_keeps_result(work: Path) -> None:
    """Выгрузка не изменяет ``result.json``."""
    save_edits(work / "edits.json", make_edits(work))
    before = (work / "result.json").read_bytes()
    from tender.edited_export import build_edited_xlsx

    build_edited_xlsx("t")
    assert (work / "result.json").read_bytes() == before


def test_stale_edits_rejected(work: Path) -> None:
    """Устаревшие правки — ошибка и в выгрузке, и в журнале."""
    from tender.edited_export import STALE_TEXT, build_edited_xlsx, write_feedback

    save_edits(work / "edits.json", Edits(base="старый"))
    with pytest.raises(ValueError, match=STALE_TEXT):
        build_edited_xlsx("t")
    with pytest.raises(ValueError, match=STALE_TEXT):
        write_feedback("t")


def test_write_feedback_actions(work: Path) -> None:
    """Журнал содержит изменения, удаление и добавление."""
    from tender.edited_export import write_feedback

    save_edits(work / "edits.json", make_edits(work))
    path = write_feedback("t")
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [row["action"] for row in rows] == ["changed", "deleted", "added"]
    assert rows[0]["after"]["quantity"] == 77
    assert rows[1]["after"] is None
    assert rows[2]["before"] is None
    assert rows[2]["after"]["name"] == "Новая"


def test_write_feedback_is_rewritten(work: Path) -> None:
    """Повторный вызов перезаписывает файл, а не дополняет его."""
    from tender.edited_export import write_feedback

    save_edits(work / "edits.json", make_edits(work))
    path = write_feedback("t")
    first = path.read_text(encoding="utf-8")
    second = write_feedback("t").read_text(encoding="utf-8")
    assert second == first
    assert len(second.splitlines()) == 3


def test_a8_pending_blocks_export(work):
    from tender.edited_export import build_edited_xlsx
    (work / ".needs-assembly").touch()
    with pytest.raises(ValueError, match="сборку"):
        build_edited_xlsx("t")


def test_inserted_row_keeps_place_in_book(work: Path) -> None:
    """Вставленная строка стоит в книге рядом со своей соседкой, а не в конце."""
    from tender.edited_export import build_edited_xlsx

    edits = Edits(
        base=result_version(work / "result.json"),
        added=[AddedPosition(**make_position("Новая", 1).model_dump(), after_row=0)],
    )
    save_edits(work / "edits.json", edits)
    out = work.parent / "out.xlsx"
    out.write_bytes(build_edited_xlsx("t"))
    text = sheet_text(out, "Мат")
    assert text.index("Балка") < text.index("Новая") < text.index("Колонна")


def test_feedback_shows_returned_rows(work: Path) -> None:
    """Возвращённая строка отмечена отдельно, удалённая своя в журнал не идёт."""
    from tender.edited_export import feedback_text

    origin = make_position("Лоток", 1)
    edits = Edits(
        base=result_version(work / "result.json"),
        added=[
            AddedPosition.of(origin.model_copy(update={"quantity": 9}), origin=origin),
            AddedPosition(name="Ошибка", deleted=True),
        ],
    )
    save_edits(work / "edits.json", edits)
    rows = [json.loads(line) for line in feedback_text("t").splitlines()]
    assert [row["action"] for row in rows] == ["returned"]
    assert (rows[0]["before"]["quantity"], rows[0]["after"]["quantity"]) == (1, 9)
    assert "after_row" not in rows[0]["after"]
