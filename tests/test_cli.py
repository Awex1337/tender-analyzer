"""Tests for the command line interface."""

from __future__ import annotations

from pathlib import Path

import openpyxl
import pytest

from tender.cli import main
from tender.schema import load_positions


def _write_gold_book(path: Path) -> Path:
    """Create a «Мат» workbook with two groups and three positions.

    ``load_gold`` reads columns ``B..I``, so the name lives in column C, the unit
    in D, the quantity in E and the note in I.
    """
    book = openpyxl.Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.title = "Мат"

    rows: list[tuple[str | None, str | None, float | None, str | None]] = [
        ("ОБОРУДОВАНИЕ 1", None, None, None),
        ("Насос центробежный", "шт", 2.0, None),
        ("Задвижка клиновая", "шт", 1.0, "поставка заказчика"),
        ("МАТЕРИАЛЫ", None, None, None),
        ("Кабель ВВГнг 3х2.5", "м", 100.0, None),
        ("ИТОГО", None, None, None),
    ]
    for offset, (name, unit, quantity, note) in enumerate(rows, start=1):
        sheet.cell(row=offset, column=3, value=name)
        if unit is not None:
            sheet.cell(row=offset, column=4, value=unit)
        if quantity is not None:
            sheet.cell(row=offset, column=5, value=quantity)
        if note is not None:
            sheet.cell(row=offset, column=9, value=note)

    book.save(path)
    return path


def _write_legacy_book(path: Path) -> Path:
    """Create a workbook in the legacy format with two positions."""
    book = openpyxl.Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.title = "Смета"

    headers = ["Наименование", "Марка", "Количество", "Ед_изм", "Тип"]
    for column, header in enumerate(headers, start=1):
        sheet.cell(row=1, column=column, value=header)

    rows: list[tuple[str | None, str | None, str | None, str | None, str | None]] = [
        ("Насос центробежный", "НС-50", "2 шт.", "шт", "Основное оборудование"),
        ("Кабель ВВГнг 3х2.5", None, "100 м", "м", "Расходный материал"),
    ]
    for row_offset, values in enumerate(rows, start=2):
        for column, value in enumerate(values, start=1):
            if value is not None:
                sheet.cell(row=row_offset, column=column, value=value)

    book.save(path)
    return path


def _prepare_lists(tmp_path: Path) -> tuple[Path, Path]:
    """Produce a gold and a prediction JSON file through the CLI."""
    book = _write_gold_book(tmp_path / "Расчет.xlsx")
    legacy = _write_legacy_book(tmp_path / "Старый.xlsx")
    gold_path = tmp_path / "gold.json"
    pred_path = tmp_path / "pred.json"

    assert (
        main(
            ["gold", "--book", str(book), "--tender", "Т-1", "--out", str(gold_path)]
        )
        == 0
    )
    assert (
        main(
            [
                "legacy",
                "--xlsx",
                str(legacy),
                "--tender",
                "Т-1",
                "--out",
                str(pred_path),
            ]
        )
        == 0
    )
    return gold_path, pred_path


def test_gold_writes_json_and_prints_counts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    book = _write_gold_book(tmp_path / "Расчет.xlsx")
    out = tmp_path / "nested" / "gold.json"

    code = main(["gold", "--book", str(book), "--tender", "Т-1", "--out", str(out)])

    assert code == 0
    printed = capsys.readouterr().out
    assert "Всего позиций: 3" in printed
    assert "ОБОРУДОВАНИЕ 1: 2" in printed
    assert "МАТЕРИАЛЫ: 1" in printed
    assert "Позиций от заказчика: 1" in printed

    stored = load_positions(out)
    assert stored.origin == "gold"
    assert len(stored.positions) == 3


def test_gold_default_out_uses_data_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    book = _write_gold_book(tmp_path / "Расчет.xlsx")
    data = tmp_path / "data"
    monkeypatch.setenv("TENDER_DATA_DIR", str(data))

    code = main(["gold", "--book", str(book), "--tender", "Тендер-7"])

    assert code == 0
    expected = data / "gold" / "Тендер-7.json"
    assert expected.is_file()
    assert load_positions(expected).origin == "gold"


def test_legacy_writes_pred_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    book = _write_legacy_book(tmp_path / "Старый.xlsx")
    out = tmp_path / "pred.json"

    code = main(["legacy", "--xlsx", str(book), "--tender", "Т-1", "--out", str(out)])

    assert code == 0
    assert "Всего позиций: 2" in capsys.readouterr().out

    stored = load_positions(out)
    assert stored.origin == "legacy"
    assert [position.name for position in stored.positions] == [
        "Насос центробежный",
        "Кабель ВВГнг 3х2.5",
    ]


def test_eval_prints_report_and_writes_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    gold_path, pred_path = _prepare_lists(tmp_path)
    report = tmp_path / "reports" / "eval.md"

    code = main(
        [
            "eval",
            "--gold",
            str(gold_path),
            "--pred",
            str(pred_path),
            "--report",
            str(report),
        ]
    )

    assert code == 0
    printed = capsys.readouterr().out
    assert "# Отчёт сверки с эталоном" in printed
    assert "Метрики" in printed

    text = report.read_text(encoding="utf-8")
    assert text.startswith("# Отчёт сверки с эталоном")
    assert "Метрики" in text


def test_eval_without_report_only_prints(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    gold_path, pred_path = _prepare_lists(tmp_path)

    code = main(["eval", "--gold", str(gold_path), "--pred", str(pred_path)])

    assert code == 0
    assert "Метрики" in capsys.readouterr().out


def test_missing_file_reports_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "нет.xlsx"

    code = main(["gold", "--book", str(missing), "--tender", "Т-1"])

    assert code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Ошибка" in captured.err


def test_eval_missing_prediction_reports_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = str(tmp_path / "нет.json")

    code = main(["eval", "--gold", missing, "--pred", missing])

    assert code == 1
    assert "Ошибка" in capsys.readouterr().err


def test_no_subcommand_prints_help(capsys: pytest.CaptureFixture[str]) -> None:
    code = main([])

    assert code == 0
    printed = capsys.readouterr().out
    assert "gold" in printed
    assert "legacy" in printed
    assert "eval" in printed
