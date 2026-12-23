"""Тесты модуля ``tender.assemble.store``: чтение и атомарная запись результатов."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tender.assemble.store import (
    NODE_DETAILS_JSON,
    REJECTED_JSON,
    REPORT_MD,
    RESULT_JSON,
    RESULT_XLSX,
    read_json_list,
    write_outputs,
)
from tender.schema import (
    Category,
    NodeDetail,
    Position,
    PositionList,
    RejectedPosition,
    load_positions,
)

NAMES = [RESULT_XLSX, RESULT_JSON, REJECTED_JSON, NODE_DETAILS_JSON, REPORT_MD]


def make_position(name: str, qty: float = 1.0) -> Position:
    """Позиция с кириллическим названием для проверки записи."""
    return Position(
        name=name,
        mark="М-1",
        quantity=qty,
        unit="шт",
        category=Category.EQUIPMENT,
    )


def test_write_outputs_creates_and_returns_five_files(tmp_path: Path) -> None:
    positions = [make_position("Балка настильная")]
    paths = write_outputs(
        tmp_path,
        "tender-1",
        positions,
        [],
        [],
        [],
        [],
        [],
        "Отчёт сборки",
    )

    assert paths == [str(tmp_path / name) for name in NAMES]
    for name in NAMES:
        assert (tmp_path / name).exists()


def test_result_json_round_trip_keeps_names(tmp_path: Path) -> None:
    positions = [make_position("Балка настильная"), make_position("Колонна", qty=4.0)]
    write_outputs(tmp_path, "tender-1", positions, [], [], [], [], [], "Отчёт")

    loaded = load_positions(tmp_path / RESULT_JSON)
    assert isinstance(loaded, PositionList)
    assert loaded.tender == "tender-1"
    assert loaded.origin == "pipeline"
    assert [p.name for p in loaded.positions] == [p.name for p in positions]


def test_cyrillic_is_stored_literally(tmp_path: Path) -> None:
    write_outputs(tmp_path, "tender-1", [make_position("Балка")], [], [], [], [], [], "Отчёт")

    text = (tmp_path / RESULT_JSON).read_text(encoding="utf-8")
    assert "Балка" in text
    assert "\\u" not in text
    assert text.endswith("\n")


def test_no_temporary_files_remain(tmp_path: Path) -> None:
    write_outputs(tmp_path, "tender-1", [], [], [], [], [], [], "Отчёт")

    leftovers = [p.name for p in tmp_path.iterdir() if ".tmp" in p.name]
    assert leftovers == []


def test_failure_keeps_old_files_and_cleans_temp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_outputs(tmp_path, "tender-1", [make_position("Балка")], [], [], [], [], [], "Отчёт")
    old_json = (tmp_path / RESULT_JSON).read_text(encoding="utf-8")
    old_xlsx = (tmp_path / RESULT_XLSX).read_bytes()

    def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("нет Excel")

    monkeypatch.setattr("tender.assemble.store.export_result_xlsx", boom)

    with pytest.raises(RuntimeError):
        write_outputs(tmp_path, "tender-2", [], [], [], [], [], [], "Отчёт")

    assert (tmp_path / RESULT_JSON).read_text(encoding="utf-8") == old_json
    assert (tmp_path / RESULT_XLSX).read_bytes() == old_xlsx
    assert [p.name for p in tmp_path.iterdir() if ".tmp" in p.name] == []


def test_read_json_list_missing_file(tmp_path: Path) -> None:
    assert read_json_list(tmp_path / "нет.json", Position) == []


def test_read_json_list_reads_positions(tmp_path: Path) -> None:
    positions = [make_position("Балка"), make_position("Колонна")]
    path = tmp_path / REJECTED_JSON
    payload = [p.model_dump(mode="json") for p in positions]
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    loaded = read_json_list(path, Position)
    assert [p.name for p in loaded] == [p.name for p in positions]


def test_rejected_and_details_are_json_lists(tmp_path: Path) -> None:
    position = make_position("Балка")
    rejected = [RejectedPosition(position=position, reason="нет пары")]
    details = [NodeDetail(node="Н-1", count=2.0, position=position)]

    write_outputs(tmp_path, "tender-1", [position], rejected, details, [], [], [], "Отчёт")

    rejected_data = json.loads((tmp_path / REJECTED_JSON).read_text(encoding="utf-8"))
    details_data = json.loads((tmp_path / NODE_DETAILS_JSON).read_text(encoding="utf-8"))
    assert [item["reason"] for item in rejected_data] == ["нет пары"]
    assert [item["node"] for item in details_data] == ["Н-1"]
    assert read_json_list(tmp_path / REJECTED_JSON, RejectedPosition)[0].reason == "нет пары"
    assert read_json_list(tmp_path / NODE_DETAILS_JSON, NodeDetail)[0].count == 2.0


def test_a8_interrupted_publication(tmp_path, monkeypatch):
    from tender import safe_store
    write_outputs(tmp_path, "a", [make_position("A")], [], [], [], [], [], "A")
    before = {p: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()}
    replace = safe_store.os.replace

    def fail(src, dest):
        if Path(dest).name == "rejected.json":
            raise KeyboardInterrupt()
        replace(src, dest)

    monkeypatch.setattr(safe_store.os, "replace", fail)
    with pytest.raises(KeyboardInterrupt):
        write_outputs(tmp_path, "b", [], [], [], [], [], [], "B")
    assert before == {p: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()}
    safe_store.check_ready(tmp_path)


def test_a8_process_exit(tmp_path):
    import subprocess
    import sys
    from tender.safe_store import check_ready, recover
    (tmp_path / "result.json").write_bytes(b"old")
    code = """
import os
from pathlib import Path
from tender.safe_store import publish
wd = Path.cwd()
replace = os.replace
def stop(src, dst):
    replace(src, dst)
    os._exit(71)
os.replace = stop
(wd / "new").write_bytes(b"new")
publish(wd, {"result.json": wd / "new"})
"""
    prefix = f"import sys; sys.path.insert(0, {str(Path(__file__).resolve().parents[1] / 'src')!r})\n"
    assert subprocess.run([sys.executable, "-c", prefix + code], cwd=tmp_path).returncode == 71
    with pytest.raises(ValueError):
        check_ready(tmp_path)
    assert (tmp_path / "result.json").read_bytes() == b"new"
    recover(tmp_path)
    recover(tmp_path)
    assert (tmp_path / "result.json").read_bytes() == b"old"
