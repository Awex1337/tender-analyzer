"""CLI-тест сборки перечня: реальный пайплайн вместо временной заглушки."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tender.assemble import pipeline
from tender.cli import main
from tender.schema import Position, PositionList, SourceRef, load_positions, save_positions


def _positions() -> PositionList:
    """Два одинаковых наименования с разными количествами: конфликт количеств."""
    return PositionList(
        tender="t",
        origin="pipeline",
        positions=[
            Position(
                name="Кабель ВВГнг 4х2,5",
                unit="м",
                quantity=760.0,
                source=SourceRef(file="ТЧ.docx", table=1, row=1),
            ),
            Position(
                name="Кабель ВВГнг 4х2,5",
                unit="м",
                quantity=750.0,
                source=SourceRef(file="ВОР.xlsx", sheet="Лист 1", row=1),
            ),
        ]
    )


def test_assemble_uses_real_pipeline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``tender assemble`` пишет отчёт и отброшенные позиции, а не только JSON."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    wd = tmp_path / "work" / "t"
    wd.mkdir(parents=True)
    save_positions(wd / "positions.json", _positions())

    assert main(["assemble", "--tender", "t", "--no-llm"]) == 0

    output = capsys.readouterr().out
    assert "Конфликтов количеств: 1" in output
    assert (wd / "assemble_report.md").is_file()
    assert (wd / "rejected.json").is_file()

    result = load_positions(wd / "result.json")
    assert len(result.positions) == 1
    assert result.positions[0].quantity == 760.0


def test_cli_and_bench_share_the_pipeline_run_assemble() -> None:
    """CLI и замер качества вызывают одну и ту же функцию реального пайплайна."""
    from tender import bench, cli

    assert cli.run_assemble is pipeline.run_assemble
    assert bench.run_assemble is pipeline.run_assemble
