"""Замечания о расхождении количества: новых не записать, старые применяются."""

import json

import pytest

from tender.assemble.pipeline import run_assemble
from tender.cli import main
from tender.config import work_dir
from tender.edits import applied, open_edits, save_edits, set_row, transfer_saved
from tender.safe_store import DRAWING_REVIEWS
from tender.schema import Position, PositionList, SourceRef, save_positions


def _save(wd, *positions):
    save_positions(
        wd / "positions.json",
        PositionList(tender="example", origin="pipeline", positions=list(positions)),
    )


def _pipe(name="Труба", row=22, quantity=12.5, snippet="PDFium · 3. Материалы · 8 | Труба"):
    source = SourceRef(file="other.pdf", page=7, row=row, table=2, snippet=snippet)
    return Position(name=name, unit="м", quantity=quantity, sources=[source])


def _note(position):
    """Замечание в том виде, в каком его записывала прежняя команда."""
    return dict(
        source=position.sources[0].model_dump(exclude_none=True),
        reference=dict(file="notes.xlsx", sheet="Заявка", row=3,
                       snippet=f"{position.name} , 18 м. Замечание — Иван"),
        value="18 м", author="Иван", original=position.quantity, unit=position.unit,
    )


@pytest.fixture
def wd(tmp_path, monkeypatch):
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    folder = work_dir("example")
    folder.mkdir(parents=True)
    _save(folder, _pipe(), _pipe("Лоток", row=23))
    run_assemble("example")
    return folder


def _register(wd, *notes):
    path = wd / DRAWING_REVIEWS
    path.write_text(json.dumps(notes, ensure_ascii=False), encoding="utf8")
    return path


def test_command_is_removed():
    with pytest.raises(SystemExit):
        main(["drawing-conflict"])


def test_old_note_and_transfer(wd):
    ps, e, _ = open_edits(wd)
    index = next(i for i, p in enumerate(ps) if p.name == "Труба")
    e = set_row(e, index, ps[index], after=ps[index].model_copy(update={"note": "сохранить"}))
    save_edits(wd / "edits.json", e)
    register = _register(wd, _note(_pipe()))
    before = register.read_bytes()
    run_assemble("example")
    transfer_saved(wd)
    ps, e, stale = open_edits(wd)
    index = next(i for i, p in enumerate(ps) if p.name == "Труба")
    assert not stale and not ps[1 - index].qty_conflict
    p = applied(ps[index], e.rows[index])
    assert p.quantity is None and p.qty_conflict and len(p.sources) == 2
    assert all(t in p.note for t in ("notes.xlsx", "сохранить", "12.5 м", "18 м"))
    with pytest.raises(ValueError):
        set_row(e, index, ps[index], checked=True)
    with pytest.raises(ValueError):
        set_row(e, index, ps[index], after=ps[index].model_copy(update={"quantity": 18}))
    original = (wd / "result.json").read_bytes()
    run_assemble("example")
    assert (wd / "result.json").read_bytes() == original
    assert register.read_bytes() == before


def test_note_finds_row_after_reading_changed(wd):
    """Чертёж теперь читается обычной таблицей: номер и текст строки другие, строка та же."""
    _register(wd, _note(_pipe()))
    _save(wd, _pipe(row=4, snippet="8 | Труба | м | 12,5"), _pipe("Лоток", row=5))
    run_assemble("example")
    ps, _, _ = open_edits(wd)
    assert {p.name: p.qty_conflict for p in ps} == {"Труба": True, "Лоток": False}


@pytest.mark.parametrize("rows", [
    [_pipe("Кабель", snippet="1 | Кабель")],
    [_pipe(quantity=20, snippet="1 | Труба")],
])
def test_source_changed(wd, rows):
    """Строка с замечанием изменилась: сборка просит проверить, замечание остаётся в файле."""
    register = _register(wd, _note(_pipe()))
    before = register.read_bytes()
    _save(wd, *rows)
    with pytest.raises(ValueError, match="Источник"):
        run_assemble("example")
    assert register.read_bytes() == before
