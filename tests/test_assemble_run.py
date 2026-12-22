"""Тесты конвейера сборки: чтение результатов разбора и запись итоговых файлов."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tender.assemble.run import run_assemble
from tender.config import work_dir
from tender.schema import Category, Position, PositionList

SLUG = "test-tender"


def _write_json(path: Path, payload: Any) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _make_inputs(folder: Path) -> None:
    """Создать синтетические входные файлы рабочей папки тендера."""
    folder.mkdir(parents=True, exist_ok=True)
    positions = PositionList(
        tender=SLUG,
        origin="pipeline",
        positions=[
            Position(
                name="Кабель ВВГнг(А)-LS 3х2,5",
                unit="м",
                quantity=100.0,
                sources=[{"file": "a.xlsx", "sheet": "Спецификация", "row": 2}],
            ),
            Position(
                name="Кабель ВВГнг(А)-LS 3х2,5",
                unit="м",
                quantity=50.0,
                sources=[{"file": "b.xlsx", "sheet": "Ведомость", "row": 5}],
            ),
            Position(
                name="Лестница маршевая ЛМ-1",
                unit="шт",
                quantity=2.0,
                note="Поставка силами заказчика",
                sources=[{"file": "a.xlsx", "sheet": "Спецификация", "row": 3}],
            ),
        ],
    )
    _write_json(folder / "positions.json", positions.model_dump(mode="json"))
    _write_json(
        folder / "works.json",
        [{"name": "Монтаж кабельного журнала", "unit": "комп", "quantity": 1.0}],
    )
    _write_json(
        folder / "machines.json",
        [{"name": "Автокран", "mark": "КС-3574", "quantity": 2.0}],
    )
    _write_json(
        folder / "dismantled.json",
        [{"name": "Стеллаж металлический", "unit": "шт", "quantity": 3.0}],
    )


def test_run_assemble_writes_all_outputs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    folder = work_dir(SLUG)
    _make_inputs(folder)

    summary = run_assemble(SLUG)

    assert summary.raw == 3
    assert summary.positions >= 1
    assert summary.saved == [
        "result.json",
        "rejected.json",
        "node_details.json",
        "result.xlsx",
        "assemble_report.md",
    ]
    for name in summary.saved:
        assert (folder / name).exists()

    result = PositionList.model_validate_json((folder / "result.json").read_text("utf-8"))
    assert result.origin == "pipeline"
    assert result.tender == SLUG
    assert any(position.customer_supplied for position in result.positions)
    assert all(position.category is not None for position in result.positions)

    report = (folder / "assemble_report.md").read_text("utf-8")
    assert "Сборка перечня" in report
    assert "Конфликтов количества" in report


def test_run_assemble_is_deterministic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    folder = work_dir(SLUG)
    _make_inputs(folder)

    run_assemble(SLUG)
    first = (folder / "result.json").read_text("utf-8")
    run_assemble(SLUG)
    second = (folder / "result.json").read_text("utf-8")

    assert first == second


def test_run_assemble_leaves_inputs_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    folder = work_dir(SLUG)
    _make_inputs(folder)
    before = {path.name: path.read_bytes() for path in sorted(folder.iterdir())}

    run_assemble(SLUG)

    after = {path.name: path.read_bytes() for path in sorted(folder.iterdir())}
    for name, data in before.items():
        assert after[name] == data


def test_run_assemble_missing_positions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    folder = work_dir(SLUG)
    folder.mkdir(parents=True, exist_ok=True)

    with pytest.raises(FileNotFoundError) as exc:
        run_assemble(SLUG)

    assert str(exc.value) == f"нет позиций, сначала выполните tender extract --tender {SLUG}"


def test_run_assemble_optional_files_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    folder = work_dir(SLUG)
    folder.mkdir(parents=True, exist_ok=True)
    _write_json(
        folder / "positions.json",
        PositionList(
            tender=SLUG,
            origin="pipeline",
            positions=[Position(name="Кабель ВВГнг(А)-LS 3х2,5", unit="м", quantity=10.0)],
        ).model_dump(mode="json"),
    )

    summary = run_assemble(SLUG)

    assert summary.raw == 1
    assert (folder / "result.xlsx").exists()
    assert (folder / "assemble_report.md").exists()
