"""Сбои публикации описи и повторное использование рабочих копий."""

import multiprocessing
import os
from pathlib import Path

import pytest
from docx import Document

from tender.bench import run_bench
from tender.edits import AddedPosition, Edits, result_version, save_edits
from tender.ingest.inventory import DocType, load_inventory, sha256_file
from tender.ingest.overrides import OVERRIDES_NAME
from tender.ingest.pipeline import build_inventory
from tender.schema import Position, PositionList, load_positions, save_positions
from tender.ui.documents import set_relevant, set_type

NAME = "Техническая часть.docx"
ITEM = "Кабель ВВГнг 3х4"


def _write(path: Path, quantity: int) -> None:
    doc = Document()
    doc.add_paragraph("Техническая часть")
    table = doc.add_table(rows=2, cols=3)
    for row, values in zip(table.rows, [("Наименование", "Ед. изм.", "Количество"), (ITEM, "м", str(quantity))]):
        for cell, text in zip(row.cells, values):
            cell.text = text
    doc.save(path)


@pytest.fixture
def package(tmp_path, monkeypatch):
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    raw = tmp_path / "tenders" / "demo" / "raw"
    raw.mkdir(parents=True)
    work = tmp_path / "work" / "demo"
    save_positions(tmp_path / "gold" / "demo.json", PositionList(
        tender="demo", origin="gold", positions=[Position(name=ITEM, quantity=80, unit="м")]
    ))
    return raw, work


def _prepare(raw, work):
    _write(raw / NAME, 20)
    (raw / "b.txt").write_text("sample")
    build_inventory(raw, work, "demo")
    set_type("demo", NAME, DocType.TECH_PART)
    set_relevant("demo", "b.txt", False)
    result = work / "result.json"
    save_positions(result, PositionList(
        tender="demo", origin="pipeline", positions=[Position(name=ITEM, quantity=20, unit="м")]
    ))
    save_edits(work / "edits.json", Edits(
        base=result_version(result), added=[AddedPosition(name="Щит", quantity=2, unit="шт")]
    ))
    _write(raw / NAME, 80)
    return {p: p.read_bytes() for p in (work / "result.json", work / "edits.json", work / OVERRIDES_NAME)}


def _interrupt(raw, work, point):
    """Операция может завершиться до того, как вызывающий код увидит отказ."""
    rename, replace = Path.rename, Path.replace
    current = work / "files"

    def fail(where):
        if point == where:
            if where in ("backup", "install", "publish"):
                raise KeyboardInterrupt(where)
            raise OSError(where)
        if point == "exit_" + where:
            os._exit(73)

    def move(src, dst):
        if src == current and dst.name == "previous":
            step = "backup"
        elif dst == current and src.name == "files":
            step = "install"
        elif src == current and dst.name == "files":
            step = "undo_install"
        elif dst == current and src.name == "previous":
            step = "restore"
        else:
            return rename(src, dst)
        fail("before_" + step)
        result = rename(src, dst)
        fail(step)
        return result

    def publish(src, dst):
        if dst != work / "inventory.json":
            return replace(src, dst)
        if point in ("before_undo_install", "before_restore"):
            raise OSError("publish")
        fail("before_publish")
        result = replace(src, dst)
        fail("publish")
        return result

    with pytest.MonkeyPatch.context() as patch:
        if point == "write":
            patch.setattr("tender.ingest.pipeline.save_inventory", lambda *_: fail("write"))
        patch.setattr(Path, "rename", move)
        patch.setattr(Path, "replace", publish)
        build_inventory(raw, work, "demo")


def _fail(raw, work, point):
    if point.startswith("exit_"):
        child = multiprocessing.get_context("spawn").Process(target=_interrupt, args=(raw, work, point))
        child.start()
        child.join(30)
        assert child.exitcode == 73
    else:
        with pytest.raises((OSError, KeyboardInterrupt), match=point):
            _interrupt(raw, work, point)


def _consistent(work, expected):
    inv = load_inventory(work / "inventory.json")
    for record in inv.documents:
        assert record.sha256 == sha256_file(work / "files" / record.path)
    assert (work / "files" / NAME).read_bytes() == expected


@pytest.mark.parametrize("point", [
    "write", "before_backup", "backup", "before_install", "install", "before_publish",
    "before_undo_install", "before_restore", "publish", "exit_backup", "exit_install", "exit_publish",
])
def test_interrupted_publication(package, point):
    raw, work = package
    saved = _prepare(raw, work)
    old = (work / "files" / NAME).read_bytes()
    new = (raw / NAME).read_bytes()
    original_inventory = (work / "inventory.json").read_bytes()
    _fail(raw, work, point)
    assert all(p.read_bytes() == data for p, data in saved.items())
    committed = point in ("publish", "exit_publish")
    if not committed:
        assert (work / "inventory.json").read_bytes() == original_inventory
        assert any(p.read_bytes() == old for p in work.rglob(NAME))
    if (work / ".ingest-pending").exists():
        with pytest.raises(ValueError, match="описи"):
            load_inventory(work / "inventory.json")
    else:
        _consistent(work, new if committed else old)
    # Возврат исходника А не должен маскировать оставшиеся рабочие файлы Б.
    if not committed:
        (raw / NAME).write_bytes(old)
    build_inventory(raw, work, "demo", keep=True)
    _consistent(work, new if committed else old)
    if not committed:
        assert (work / "inventory.json").read_bytes() == original_inventory
    assert all(p.read_bytes() == data for p, data in saved.items())
    assert not (work / ".ingest-pending").exists()


def _bench():
    return run_bench(["demo"], make_llm=None, make_ocr=None, no_llm=True)


@pytest.mark.parametrize("point", ["publish", "exit_install", "mixed"])
def test_bench_reads_correct_quantity(package, point):
    raw, work = package
    _prepare(raw, work)
    old = (work / "files" / NAME).read_bytes()
    if point == "mixed":
        build_inventory(raw, work, "demo")
        (work / "files" / NAME).write_bytes(old)
    else:
        _fail(raw, work, point)
    assert _bench().failed == 0
    assert [p.quantity for p in load_positions(work / "result.json").positions] == [80]
    _consistent(work, (raw / NAME).read_bytes())


def test_no_inventory_empty_raw_preserves_files(package):
    raw, work = package
    saved = _prepare(raw, work)
    (work / "inventory.json").unlink()
    for path in raw.iterdir():
        path.unlink()
    original = work / "files" / NAME
    saved[original] = original.read_bytes()
    assert _bench().failed == 1
    assert all(p.read_bytes() == data for p, data in saved.items())


def test_empty_new_package_allows_inventory_but_not_bench(package):
    raw, work = package
    assert _bench().failed == 1
    assert build_inventory(raw, work, "demo").documents == []
    assert _bench().failed == 1


def test_repeated_rollback_failure_keeps_backup(package):
    raw, work = package
    saved = _prepare(raw, work)
    old = (work / "files" / NAME).read_bytes()
    _fail(raw, work, "before_restore")
    _fail(raw, work, "before_restore")
    assert (work / ".ingest-pending" / "previous" / NAME).read_bytes() == old
    assert all(p.read_bytes() == data for p, data in saved.items())
    build_inventory(raw, work, "demo")
    _consistent(work, (raw / NAME).read_bytes())


def test_mixed_copies_block_direct_extraction(package):
    from tender.extract.run import run_extract

    raw, work = package
    saved = _prepare(raw, work)
    (work / "files" / NAME).write_bytes((raw / NAME).read_bytes())
    with pytest.raises(ValueError, match="не совпадают"):
        run_extract("demo")
    assert all(p.read_bytes() == data for p, data in saved.items())
