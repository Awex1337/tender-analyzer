"""Сборка перечня: шаги, отчёты и атомарная запись файлов результата."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tender.assemble.cleanup import clean_positions
from tender.assemble.run import AssembleSummary, NoPositionsError, run_assemble
from tender.schema import Position, PositionList

# Имена файлов результата в рабочем каталоге тендера.
RESULT_FILES = (
    "result.json",
    "rejected.json",
    "node_details.json",
    "result.xlsx",
    "assemble_report.md",
)

# Наименование предмета, который встречается в двух документах.
_CABLE = "Кабель ВВГнг 4х2,5"


def _vor_source(file: str = "ВОР.xlsx", sheet: str = "Лист1") -> dict[str, Any]:
    """Источник строки книги ВОР."""
    return {"file": file, "sheet": sheet, "row": 2}


def _docx_source(file: str = "ТЕХ/1.docx", table: int = 0) -> dict[str, Any]:
    """Источник строки таблицы DOCX."""
    return {"file": file, "table": table, "row": 3}


def _write_json(path: Path, payload: Any) -> None:
    """Записать произвольный JSON в ``path``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _write_positions(path: Path, positions: list[Position]) -> None:
    """Записать ``positions.json`` рабочего каталога."""
    payload = PositionList(tender="t", origin="pipeline", positions=positions)
    _write_json(path, payload.model_dump(mode="json"))


def _write_sidecar_files(wd: Path) -> None:
    """Записать ``works.json``, ``machines.json`` и ``dismantled.json``."""
    _write_json(wd / "works.json", [{"name": "Монтаж кабельного журнала", "unit": "компл", "quantity": 2.0}])
    _write_json(wd / "machines.json", [{"name": "Автокран 25 т", "quantity": 1.0}])
    _write_json(
        wd / "dismantled.json",
        [Position(name="Щит ЭМ-1", quantity=1.0, unit="шт", note="демонтаж существующего")],
    )


@pytest.fixture
def wd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Рабочий каталог тендера ``t`` в ``tmp_path``."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    root = tmp_path / "work" / "t"
    root.mkdir(parents=True)
    return root


def test_run_assemble_writes_all_files(wd: Path) -> None:
    """Сборка записывает пять файлов результата и перечисляет их в ``saved``."""
    _write_positions(
        wd / "positions.json",
        [Position(name=_CABLE, quantity=760.0, unit="м", sources=[_docx_source()])],
    )
    _write_sidecar_files(wd)

    summary = run_assemble("t")

    assert isinstance(summary, AssembleSummary)
    assert summary.raw == summary.positions == 1
    assert [Path(name).name for name in summary.saved] == list(RESULT_FILES)
    for name in RESULT_FILES:
        assert (wd / name).is_file(), name


def test_run_assemble_merges_documents_and_flags_conflict(wd: Path) -> None:
    """Строка DOCX 760 м и строка ВОР 750 м дают одну позицию с расхождением."""
    _write_positions(
        wd / "positions.json",
        [
            Position(name=_CABLE, quantity=760.0, unit="м", sources=[_docx_source()]),
            Position(name=_CABLE, quantity=750.0, unit="м", sources=[_vor_source()]),
        ],
    )

    run_assemble("t")

    payload = json.loads((wd / "result.json").read_text(encoding="utf-8"))
    assert len(payload["positions"]) == 1
    position = payload["positions"][0]
    assert position["name"] == _CABLE
    assert position["quantity"] == 760.0
    assert position["unit"] == "м"
    assert position["qty_conflict"] is True


def test_run_assemble_keeps_cleanup_rejections(wd: Path) -> None:
    """Отклонённая чисткой позиция попадает в ``rejected.json``."""
    _write_positions(
        wd / "positions.json",
        [
            Position(name="ГОСТ 103-2006", quantity=1.0, unit="шт"),
            Position(name=_CABLE, quantity=100.0, unit="м", sources=[_vor_source()]),
        ],
    )

    summary = run_assemble("t")

    assert summary.rejected == 1
    rejected = json.loads((wd / "rejected.json").read_text(encoding="utf-8"))
    assert [item["position"]["name"] for item in rejected] == ["ГОСТ 103-2006"]
    assert rejected[0]["reason"] == "норматив или документ"


def test_run_assemble_marks_customer_supplied(wd: Path) -> None:
    """Примечание «поставка силами заказчика» ставит ``customer_supplied``."""
    _write_positions(
        wd / "positions.json",
        [
            Position(
                name="Щит ЭМ-1",
                quantity=1.0,
                unit="шт",
                note="поставка силами заказчика",
                sources=[_vor_source()],
            )
        ],
    )

    run_assemble("t")

    payload = json.loads((wd / "result.json").read_text(encoding="utf-8"))
    assert payload["positions"][0]["customer_supplied"] is True


def test_run_assemble_without_positions_raises(wd: Path) -> None:
    """Без ``positions.json`` сообщается точный текст подсказки."""
    with pytest.raises(NoPositionsError) as error:
        run_assemble("t")

    assert str(error.value) == "нет позиций, сначала выполните tender extract --tender t"


def test_run_assemble_allows_missing_sidecar_files(wd: Path) -> None:
    """Отсутствие ``works.json``, ``machines.json`` и ``dismantled.json`` не мешает."""
    _write_positions(
        wd / "positions.json",
        [Position(name=_CABLE, quantity=100.0, unit="м", sources=[_vor_source()])],
    )

    summary = run_assemble("t")

    assert summary.positions == 1
    assert (wd / "result.json").is_file()


def test_run_assemble_does_not_touch_input_files(wd: Path) -> None:
    """Входные файлы остаются байт в байт прежними."""
    _write_positions(
        wd / "positions.json",
        [Position(name=_CABLE, quantity=760.0, unit="м", sources=[_docx_source()])],
    )
    _write_sidecar_files(wd)
    before = {path.name: path.read_bytes() for path in wd.iterdir()}

    run_assemble("t")

    for name, data in before.items():
        assert (wd / name).read_bytes() == data, name


def test_run_assemble_is_repeatable(wd: Path) -> None:
    """Повторный прогон даёт тот же ``result.json``."""
    _write_positions(
        wd / "positions.json",
        [
            Position(name=_CABLE, quantity=760.0, unit="м", sources=[_docx_source()]),
            Position(name=_CABLE, quantity=750.0, unit="м", sources=[_vor_source()]),
        ],
    )

    run_assemble("t")
    first = (wd / "result.json").read_bytes()
    run_assemble("t")

    assert (wd / "result.json").read_bytes() == first


def test_run_assemble_keeps_old_results_when_export_fails(
    wd: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Сбой записи книги оставляет прежние результаты и не оставляет временных файлов."""
    _write_positions(
        wd / "positions.json",
        [Position(name=_CABLE, quantity=100.0, unit="м", sources=[_vor_source()])],
    )
    run_assemble("t")
    old_json = (wd / "result.json").read_bytes()
    old_xlsx = (wd / "result.xlsx").read_bytes()

    def boom(**kwargs: Any) -> None:
        raise RuntimeError("нет места на диске")

    monkeypatch.setattr("tender.assemble.run.export_result_xlsx", boom)

    with pytest.raises(RuntimeError):
        run_assemble("t")

    assert (wd / "result.json").read_bytes() == old_json
    assert (wd / "result.xlsx").read_bytes() == old_xlsx
    assert not [path for path in wd.iterdir() if path.name.endswith((".tmp", ".tmp.xlsx"))]


def test_run_assemble_accepts_position_without_sources(wd: Path) -> None:
    """Позиция без источников проходит сборку и попадает в результат."""
    _write_positions(
        wd / "positions.json",
        [Position(name="Заглушка 20″", quantity=4.0, unit="шт")],
    )

    summary = run_assemble("t")

    assert summary.positions == 1
    payload = json.loads((wd / "result.json").read_text(encoding="utf-8"))
    assert payload["positions"][0]["name"] == "Заглушка 20″"


def test_cleanup_rejects_gost_row() -> None:
    """Строка «ГОСТ 103-2006» отклоняется чисткой как норматив."""
    kept, rejected = clean_positions([Position(name="ГОСТ 103-2006", quantity=1.0)])

    assert kept == []
    assert [item.reason for item in rejected] == ["норматив или документ"]
