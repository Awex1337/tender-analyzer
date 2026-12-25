"""Замер качества: журнал bench.csv, отчёты и устойчивость к сбою тендера."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

import openpyxl
import pytest
from docx import Document

from tender.bench import run_bench
from tender.config import data_dir, gold_dir, work_dir
from tender.schema import Position, PositionList, save_positions

# Заголовок журнала bench.csv из ТЗ.
EXPECTED_HEADER = (
    "date,tag,commit,tender,model,ocr,ocr_dpi,ocr_psm,recall,precision,"
    "quantity_accuracy,unit_accuracy,category_accuracy,unit_coverage,"
    "category_coverage,raw_recall,raw_precision,raw_quantity_accuracy,gold,pred,"
    "extra,duration_s,llm_calls,cache_hits,prompt_tokens,completion_tokens"
)

# Строка заголовков книги ВОР.
_VOR_HEADER = ("Наименование работ", "Ед. изм.", "Кол-во", "Формула расчета")

# Строки данных книги ВОР: работа и её формула расчёта объёма.
_VOR_ROWS = (
    ("Монтаж кабельного журнала", "компл", 2.0, "К1 х 2"),
    ("Кабель ВВГнг(А)-LS 3х2,5", "м", 120.0, "120"),
)


def _make_vor(path: Path) -> Path:
    """Книга ВОР с заголовком, двумя работами и формулами расчёта."""
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "ВОР"
    sheet.append(_VOR_HEADER)
    for row in _VOR_ROWS:
        sheet.append(row)
    path.parent.mkdir(parents=True, exist_ok=True)
    book.save(path)
    return path


# Таблица технической части DOCX: заголовок и две позиции, совпадающие с эталоном.
_DOCX_TABLE = (
    ("№ п/п", "Наименование", "Ед. изм.", "Количество"),
    ("1", "Кабель ВВГнг(А)-LS 3х2,5", "м", "120"),
    ("2", "Кабель ВВГнг(А)-LS 4х2,5", "м", "80"),
)


def _make_docx(path: Path) -> Path:
    """Техническая часть DOCX: заголовок и таблица с двумя позициями."""
    document = Document()
    document.add_paragraph("Техническая часть")
    table = document.add_table(rows=len(_DOCX_TABLE), cols=len(_DOCX_TABLE[0]))
    for row_index, row in enumerate(_DOCX_TABLE):
        for column, value in enumerate(row):
            table.rows[row_index].cells[column].text = value
    path.parent.mkdir(parents=True, exist_ok=True)
    document.save(path)
    return path


def _make_gold(slug: str) -> Path:
    """Эталонный лист тендера ``slug`` в каталоге эталонов."""
    positions = PositionList(
        tender=slug,
        origin="gold",
        positions=[
            Position(name="Кабель ВВГнг(А)-LS 3х2,5", quantity=120.0, unit="м"),
            Position(name="Кабель ВВГнг(А)-LS 4х2,5", quantity=80.0, unit="м"),
        ],
    )
    target = gold_dir() / f"{slug}.json"
    save_positions(target, positions)
    return target


def _make_tender(slug: str) -> Path:
    """Сырая папка пакета тендера ``slug``."""
    raw = data_dir() / "tenders" / slug / "raw"
    _make_vor(raw / "ВОР.xlsx")
    _make_docx(raw / "Техническая часть.docx")
    _make_gold(slug)
    return raw


def _read_rows(path: Path) -> list[dict[str, str]]:
    """Строки журнала bench.csv как словари."""
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def test_bench_writes_csv_and_reports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Полный прогон: строка журнала, отчёты JSON и нулевой код возврата."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    _make_tender("alpha")

    result = run_bench(["alpha"], make_llm=None, make_ocr=None, no_llm=True)

    assert result.failed == 0
    assert len(result.rows) == 1

    csv_path = tmp_path / "bench.csv"
    assert csv_path.is_file()
    assert csv_path.read_text(encoding="utf-8").splitlines()[0] == EXPECTED_HEADER

    rows = _read_rows(csv_path)
    assert len(rows) == 1
    row = rows[0]
    assert row["tender"] == "alpha"
    assert row["gold"] == "2"
    assert row["pred"] == "2"
    assert row["extra"] == "0"
    assert row["ocr"] == "нет"
    assert float(row["recall"]) == 1.0
    assert row["duration_s"]

    report_path = result.report_dir / "alpha.json"
    assert report_path.is_file()
    payload = json.loads(report_path.read_text(encoding="utf-8"))
    assert payload["assembled"]["gold_count"] == 2
    assert payload["raw"]["gold_count"] == 2
    # Полный перечень меряется отдельно и не меняет строку журнала.
    assert payload["full"]["matched"] == 2
    assert "найдено 2 из 2" in capsys.readouterr().out


def test_bench_failure_does_not_stop_other_tenders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Тендер без эталона падает, остальные обрабатываются, прогон — неуспешный."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    _make_tender("alpha")
    (data_dir() / "tenders" / "broken" / "raw").mkdir(parents=True)

    result = run_bench(["broken", "alpha"], make_llm=None, make_ocr=None, no_llm=True)

    assert result.failed == 1
    assert [item.tender for item in result.rows] == ["broken", "alpha"]
    assert result.rows[0].error
    assert result.rows[1].error == ""

    rows = _read_rows(tmp_path / "bench.csv")
    assert [row["tender"] for row in rows] == ["broken", "alpha"]
    assert rows[0]["recall"] == ""
    assert rows[1]["recall"]


def test_bench_calls_make_ocr_without_llm_but_not_for_assemble_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OCR создаётся и без LLM, но не создаётся при ``assemble_only``."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    _make_tender("alpha")
    calls: list[str] = []

    def make_ocr() -> None:
        calls.append("ocr")
        return None

    run_bench(["alpha"], make_llm=None, make_ocr=make_ocr, no_llm=True)
    assert calls == ["ocr"]

    calls.clear()
    run_bench(
        ["alpha"],
        make_llm=None,
        make_ocr=make_ocr,
        no_llm=True,
        assemble_only=True,
    )
    assert calls == []


def test_bench_appends_to_existing_csv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Второй прогон дописывает строку, не дублируя заголовок."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    _make_tender("alpha")

    run_bench(["alpha"], make_llm=None, make_ocr=None, no_llm=True)
    run_bench(["alpha"], make_llm=None, make_ocr=None, no_llm=True)

    text = (tmp_path / "bench.csv").read_text(encoding="utf-8")
    assert text.splitlines()[0] == EXPECTED_HEADER
    assert len(_read_rows(tmp_path / "bench.csv")) == 2


def test_bench_cli_reports_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Команда ``tender bench`` возвращает ненулевой код при сбое тендера."""
    from tender.cli import main

    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    _make_tender("alpha")
    (data_dir() / "tenders" / "broken" / "raw").mkdir(parents=True)

    assert main(["bench", "--tenders", "broken,alpha", "--no-llm", "--no-ocr"]) == 1
    assert (tmp_path / "bench.csv").is_file()


def test_bench_cli_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Команда ``tender bench`` на исправном тендере завершается успехом."""
    from tender.cli import main

    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    _make_tender("alpha")

    assert main(["bench", "--tenders", "alpha", "--no-llm", "--no-ocr"]) == 0
    assert work_dir("alpha").is_dir()
