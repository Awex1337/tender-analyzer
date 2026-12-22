"""Тесты конвейера сборки ``run_assemble``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tender.assemble.pipeline import NoPositionsError, run_assemble
from tender.config import work_dir
from tender.schema import Position, PositionList, SourceRef, save_positions


def _input_positions() -> list[Position]:
    return [
        Position(
            name="Кабель ВВГнг 4х2,5",
            quantity=760,
            unit="м",
            sources=[SourceRef(file="ТЧ.docx", table=1, row=1)],
        ),
        Position(
            name="Кабель ВВГнг 4х2,5",
            quantity=750,
            unit="м",
            sources=[SourceRef(file="ВОР.xlsx", sheet="Лист 1", row=1)],
        ),
        Position(
            name="ГОСТ 103-2006",
            quantity=1,
            unit="шт",
            sources=[SourceRef(file="ВОР.xlsx", sheet="Лист 1", row=3)],
        ),
        Position(
            name="Болт М12",
            quantity=4,
            unit="шт",
            sources=[SourceRef(file="ВОР.xlsx", sheet="Лист 1", row=4)],
            note="поставка силами заказчика",
        ),
        Position(name="Гайка М12", quantity=4, unit="шт"),
    ]


@pytest.fixture
def wd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Каталог тендера ``t`` с входным ``positions.json``."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    directory = work_dir("t")
    directory.mkdir(parents=True, exist_ok=True)
    save_positions(
        directory / "positions.json",
        PositionList(tender="t", origin="pipeline", positions=_input_positions()),
    )
    return directory


def _read(path: Path) -> list[dict]:
    """Содержимое JSON-файла каталога тендера."""
    return json.loads(path.read_text(encoding="utf-8"))


def _result_positions(path: Path) -> list[dict]:
    """Позиции из ``result.json``: файл записан как ``PositionList``."""
    return _read(path)["positions"]


def test_run_assemble_writes_result(wd: Path) -> None:
    """Из пяти строк остаются три позиции, кабель складывается, ГОСТ отклоняется."""
    summary = run_assemble("t")

    result = _result_positions(wd / "result.json")
    assert len(result) == 3

    cable = next(p for p in result if p["name"].startswith("Кабель"))
    assert cable["quantity"] == 760
    assert cable["qty_conflict"] is True

    supplied = [p["name"] for p in result if p["customer_supplied"]]
    assert supplied == ["Болт М12"]

    rejected = _read(wd / "rejected.json")
    assert any("ГОСТ 103-2006" in item["position"]["name"] for item in rejected)

    assert summary.raw == 5
    assert summary.cleaned == 4
    assert summary.rejected == 1
    assert summary.conflicts == 1
    assert len(summary.saved) == 5


def test_run_assemble_keeps_input_unchanged(wd: Path) -> None:
    """``positions.json`` не перезаписывается конвейером."""
    before = (wd / "positions.json").read_bytes()
    run_assemble("t")
    assert (wd / "positions.json").read_bytes() == before


def test_run_assemble_is_idempotent(wd: Path) -> None:
    """Повторный запуск даёт тот же ``result.json``."""
    run_assemble("t")
    first = (wd / "result.json").read_bytes()
    run_assemble("t")
    assert (wd / "result.json").read_bytes() == first


def test_run_assemble_without_positions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Без ``positions.json`` — понятная ошибка с подсказкой про extract."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    with pytest.raises(NoPositionsError) as excinfo:
        run_assemble("t")
    assert str(excinfo.value) == "нет позиций, сначала выполните tender extract --tender t"
