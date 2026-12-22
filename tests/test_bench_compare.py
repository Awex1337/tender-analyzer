"""Сравнение прогонов замера качества: регрессия полноты и вывод метрик."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

import pytest

from tender.bench import (
    BENCH_CSV_NAME,
    BENCH_DIR_NAME,
    CSV_HEADER,
    bench_history,
    print_metrics,
    read_bench_rows,
    regression_warning,
    run_bench,
)
from tender.evaluate import EvalReport
from tender.schema import Position, PositionList, save_positions

# Имена ненайденных позиций в отчётах сверки.
_EARLIER_MISSED = ("Насос центробежный", "Задвижка")
_NOW_MISSED = ("Насос центробежный", "Кабель ВВГнг(А)-LS 4х2,5")


def _report(missed: tuple[str, ...], recall: float) -> EvalReport:
    """Отчёт сверки с указанными ненайденными позициями и полнотой."""
    return EvalReport(
        gold_count=2,
        pred_count=2,
        matched=2,
        missed=[Position(name=name) for name in missed],
        extras=[],
        quantity_mismatches=[],
        pred_duplicates=0,
        recall=recall,
        precision=1.0,
        quantity_accuracy=1.0,
        unit_accuracy=1.0,
        category_accuracy=1.0,
        unit_coverage=1.0,
        category_coverage=1.0,
        extra=0,
    )


def _csv_values(
    date: str,
    recall: str,
    *,
    tender: str = "t1",
    model: str = "auto",
    ocr: str = "нет",
    dpi: str = "300",
    psm: str = "6",
) -> list[str]:
    """Ячейки строки ``bench.csv`` с заданными метаданными и полнотой.

    Остальные колонки журнала остаются пустыми: сравнение прогонов опирается
    только на тендер, модель, настройки OCR и полноту.
    """
    known = {
        "date": date,
        "tag": "",
        "commit": "abc1234",
        "tender": tender,
        "model": model,
        "ocr": ocr,
        "ocr_dpi": dpi,
        "ocr_psm": psm,
        "recall": recall,
    }
    return [known.get(column, "") for column in CSV_HEADER]


def _write_bench_csv(data_dir: Path, rows: list[list[str]]) -> Path:
    """Записать ``bench.csv`` с заголовком и строками, вернуть путь журнала."""
    path = data_dir / BENCH_CSV_NAME
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(CSV_HEADER)
        writer.writerows(rows)
    return path


def _write_run_report(data_dir: Path, date: str, tender: str, missed: tuple[str, ...]) -> Path:
    """Записать JSON-отчёт прогона тендера и вернуть путь к нему."""
    path = data_dir / BENCH_DIR_NAME / date / f"{tender}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {
        "assembled": _report(missed, 1.0).model_dump(mode="json"),
        "raw": None,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


@pytest.fixture
def data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Каталог данных, заданный переменной окружения."""
    root = tmp_path / "data"
    root.mkdir()
    monkeypatch.setenv("TENDER_DATA_DIR", str(root))
    return root


def test_regression_warning_lists_positions_lost_since_previous_run(
    data: Path,
) -> None:
    """Падение полноты больше чем на 3 п.п. даёт предупреждение со списком позиций."""
    _write_run_report(data, "20250101-100000", "t1", _EARLIER_MISSED)
    previous = read_bench_rows(
        _write_bench_csv(data, [_csv_values("20250101-100000", "100.0%")])
    )[0]

    warning = regression_warning("t1", previous, _report(_NOW_MISSED, 0.9))

    assert warning is not None
    assert warning.splitlines()[0] == "ВНИМАНИЕ: полнота t1 упала с 100.0% до 90.0%"
    assert "Ранее найдены и теперь не найдены:" in warning
    assert "  Кабель ВВГнг(А)-LS 4х2,5" in warning
    assert "Задвижка" not in warning


def test_regression_warning_is_quiet_for_small_drop(data: Path) -> None:
    """Снижение полноты в пределах допуска предупреждения не даёт."""
    previous = read_bench_rows(
        _write_bench_csv(data, [_csv_values("20250101-100000", "90.0%")])
    )[0]

    assert regression_warning("t1", previous, _report(_NOW_MISSED, 0.88)) is None


def test_bench_history_matches_model_and_ocr_settings(data: Path) -> None:
    """Предыдущий прогон ищется по тендеру, модели и настройкам OCR."""
    _write_bench_csv(
        data,
        [
            _csv_values("20250101-100000", "100.0%"),
            _csv_values("20250102-110000", "95.0%", model="other"),
            _csv_values("20250103-120000", "90.0%", dpi="200"),
            _csv_values("20250104-130000", "85.0%", ocr="да"),
        ],
    )

    assert bench_history("t1", "auto", "нет", 300, 6).date == "20250101-100000"
    assert bench_history("t2", "auto", "нет", 300, 6) is None


def test_print_metrics_writes_tab_separated_rows(
    data: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``--print-metrics`` печатает строки журнала с разделителями-табуляциями."""
    _write_bench_csv(data, [_csv_values("20250101-100000", "100.0%")])

    print_metrics()

    lines = capsys.readouterr().out.splitlines()
    assert lines[0].split("\t")[0] == "date"
    assert lines[1].split("\t")[:4] == ["20250101-100000", "", "abc1234", "t1"]


def test_print_metrics_reports_missing_journal(
    data: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Без журнала ``--print-metrics`` сообщает об этом и ничего не печатает."""
    print_metrics()

    assert capsys.readouterr().out == f"Журнал не найден: {data / BENCH_CSV_NAME}\n"


def test_run_bench_prints_regression_warning(
    data: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Прогон замера печатает предупреждение о падении полноты тендера."""
    tenders = data / "tenders" / "t1"
    (tenders / "raw").mkdir(parents=True)
    (data / "gold").mkdir(parents=True)
    (data / "gold" / "t1.json").write_text(
        PositionList(tender="t1", origin="gold", positions=[]).model_dump_json(),
        encoding="utf-8",
    )
    _write_run_report(data, "20250101-100000", "t1", _EARLIER_MISSED)
    # Прогон идёт без LLM и без разбора пакета, поэтому и в журнале те же настройки.
    _write_bench_csv(
        data, [_csv_values("20250101-100000", "100.0%", model="", ocr="нет")]
    )

    wd = data / "work" / "t1"
    wd.mkdir(parents=True)
    save_positions(
        wd / "positions.json",
        PositionList(tender="t1", origin="pipeline", positions=[]),
    )

    monkeypatch.setattr("tender.bench._ensure_inventory", lambda slug: None)
    monkeypatch.setattr("tender.bench.run_extract", lambda slug, **kwargs: None)
    monkeypatch.setattr("tender.bench.run_assemble", lambda slug, llm=None: None)
    monkeypatch.setattr(
        "tender.bench.evaluate",
        lambda gold, pred, threshold=80: _report(_NOW_MISSED, 0.9),
    )

    result = run_bench(["t1"], no_llm=True, assemble_only=True)

    assert result.failed == 0
    out = capsys.readouterr().out
    assert "ВНИМАНИЕ: полнота t1 упала с 100.0% до 90.0%" in out
    assert "  Кабель ВВГнг(А)-LS 4х2,5" in out
    assert "Задвижка" not in out
