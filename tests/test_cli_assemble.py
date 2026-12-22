"""Тесты подкоманд ``assemble`` и выбора источника в ``eval``."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from tender import cli
from tender.schema import Position, PositionList


def _position(name: str, quantity: float | None = 1.0, unit: str | None = "шт") -> Position:
    """Позиция перечня с одним источником."""
    return Position(
        name=name,
        quantity=quantity,
        unit=unit,
        sources=[{"file": "vor.xlsx", "sheet": "Лист1", "row": 2}],
    )


def _write_positions(path: Path, positions: list[Position]) -> None:
    """Записать ``positions.json`` в указанном пути."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = PositionList(tender="t", origin="pipeline", positions=positions)
    path.write_text(payload.model_dump_json(indent=2), encoding="utf-8")


@pytest.fixture
def data_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Каталог данных тендера, заданный через ``TENDER_DATA_DIR``."""
    root = tmp_path / "data"
    monkeypatch.setenv("TENDER_DATA_DIR", str(root))
    return root


def test_assemble_success(data_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """``assemble`` собирает перечень и печатает русские итоги."""
    wd = data_root / "work" / "t"
    _write_positions(wd / "positions.json", [_position("Кабель ВВГнг(А)-LS 4х2,5", 100.0, "м")])

    code = cli.main(["assemble", "--tender", "t", "--no-llm"])

    assert code == 0
    out = capsys.readouterr().out
    assert "LLM отключён" in out
    assert "Позиций в разобранном перечне: 1" in out
    assert "Позиций в результате: 1" in out
    assert "Сохранено:" in out

    result = json.loads((wd / "result.json").read_text(encoding="utf-8"))
    assert result["positions"][0]["name"] == "Кабель ВВГнг(А)-LS 4х2,5"
    assert (wd / "result.xlsx").is_file()


def test_assemble_missing_positions(
    data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Без ``positions.json`` ``assemble`` сообщает об отсутствии позиций."""
    code = cli.main(["assemble", "--tender", "t", "--no-llm"])

    assert code == 1
    assert "нет позиций, сначала выполните tender extract --tender t" in capsys.readouterr().err


def test_eval_prefers_fresh_result(
    data_root: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Свежий ``result.json`` выбирается как результат сверки."""
    wd = data_root / "work" / "t"
    gold = data_root / "gold" / "t.json"
    _write_positions(gold, [_position("Кабель ВВГнг(А)-LS 4х2,5", 100.0, "м")])
    _write_positions(wd / "positions.json", [_position("Кабель ВВГнг 3х2,5", 100.0, "м")])
    _write_positions(wd / "result.json", [_position("Кабель ВВГнг(А)-LS 4х2,5", 100.0, "м")])
    older = (wd / "positions.json").stat().st_mtime - 10
    os.utime(wd / "positions.json", (older, older))

    code = cli.main(["eval", "--tender", "t", "--gold", str(gold)])

    assert code == 0
    assert f"Сверяется: {wd / 'result.json'}" in capsys.readouterr().out


def test_eval_raw_uses_positions(
    data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """С ``--raw`` всегда берётся ``positions.json``."""
    wd = data_root / "work" / "t"
    gold = data_root / "gold" / "t.json"
    _write_positions(gold, [_position("Кабель ВВГнг(А)-LS 4х2,5", 100.0, "м")])
    _write_positions(wd / "positions.json", [_position("Кабель ВВГнг 3х2,5", 100.0, "м")])
    _write_positions(wd / "result.json", [_position("Кабель ВВГнг(А)-LS 4х2,5", 100.0, "м")])

    code = cli.main(["eval", "--tender", "t", "--gold", str(gold), "--raw"])

    assert code == 0
    assert f"Сверяется: {wd / 'positions.json'}" in capsys.readouterr().out


def test_eval_raw_help_is_russian() -> None:
    """Подсказка ``--raw`` у подкоманды ``eval`` написана по-русски."""
    parser = cli._build_parser()
    eval_parser = next(
        action
        for action in parser._subparsers._group_actions[0].choices.values()
        if action.prog == "tender eval"
    )
    assert "Всегда сверять positions.json" in eval_parser.format_help()
