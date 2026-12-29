"""Тесты команд ``extract`` и ``eval --tender`` в CLI."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import openpyxl
import pytest
from record_helpers import bind_files

from tender.cli import main
from tender.config import gold_dir
from tender.ingest.inventory import (
    DocType,
    DocumentRecord,
    Inventory,
    save_inventory,
)
from tender.schema import Position, PositionList, save_positions

SLUG = "demo"

HEADER = (
    "№ пп",
    "Наименование работ",
    "Ед. изм.",
    "Кол-во (объем работ)",
    "Ссылка на чертежи",
    "Формула расчета объемов работ и расхода материалов",
    "Примечание",
)


def _write_vor(path: Path) -> Path:
    """Книга ВОР с одной позицией."""
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "ОПУ"
    sheet.append(HEADER)
    sheet.append((1, "Установка клемм", "100 шт", 4.55, "", "Клемма WDU 2,5 - 118 шт.", ""))
    path.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(path)
    return path


def _make_work(tmp_path: Path) -> Path:
    """Рабочий каталог с файлами документов и описью."""
    wd = tmp_path / "work" / SLUG
    _write_vor(wd / "files" / "ВОР" / "ВОР 1.xlsx")
    inventory = Inventory(
        tender=SLUG,
        created_at=datetime(2024, 1, 1, 12, 0, 0),
        documents=[
            _record("ВОР/ВОР 1.xlsx", ".xlsx", DocType.VOR, True),
        ],
    )
    bind_files(wd, inventory.documents)
    save_inventory(inventory, wd / "inventory.json")
    return wd


def _record(path: str, ext: str, doc_type: DocType, relevant: bool) -> DocumentRecord:
    """Запись описи документа."""
    return DocumentRecord(
        path=path,
        ext=ext,
        size=0,
        sha256="0" * 64,
        doc_type=doc_type,
        relevant=relevant,
    )


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Каталог данных во ``tmp_path`` и подготовленный рабочий каталог тендера."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    return _make_work(tmp_path)


def test_extract_missing_inventory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Без ``inventory.json`` команда сообщает об отсутствии описи."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))

    code = main(["extract", "--tender", SLUG, "--no-llm"])

    assert code == 1
    captured = capsys.readouterr()
    assert "нет описи" in captured.out + captured.err


def test_extract_missing_inventory_without_no_llm(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Без описи команда падает до обращения к LLM: ни сети, ни сообщений о модели."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))

    code = main(["extract", "--tender", SLUG])

    assert code == 1
    captured = capsys.readouterr()
    assert "нет описи" in captured.out + captured.err
    assert "Модель LLM" not in captured.out
    assert "LLM отключён" not in captured.out


def test_extract_no_llm(
    work: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``extract --no-llm`` разбирает пакет и сохраняет результаты."""
    code = main(["extract", "--tender", SLUG, "--no-llm"])

    assert code == 0
    printed = capsys.readouterr().out
    assert "LLM отключён" in printed
    assert "Работ: 1" in printed
    assert "Машин: 0" in printed
    assert f"machines.json: {work / 'machines.json'}" in printed

    assert (work / "positions.json").is_file()
    assert (work / "machines.json").is_file()


def test_eval_with_tender(
    work: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``eval --tender`` использует пути по умолчанию и сохраняет отчёт."""
    main(["extract", "--tender", SLUG, "--no-llm"])

    gold = PositionList(
        tender=SLUG,
        origin="gold",
        positions=[
            Position(name="Клемма WDU 2,5", quantity=118, unit="шт"),
        ],
    )
    save_positions(gold_dir() / f"{SLUG}.json", gold)

    code = main(["eval", "--tender", SLUG])

    assert code == 0
    assert (work / "eval.md").is_file()


def test_eval_no_arguments(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """``eval`` без аргументов сообщает об ошибке."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))

    code = main(["eval"])

    assert code == 1
    captured = capsys.readouterr()
    assert "укажите --tender или --gold и --pred" in captured.out + captured.err
