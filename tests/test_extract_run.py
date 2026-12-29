"""Тесты прогона разбора пакета тендера по описи документов."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import openpyxl
import pytest
from record_helpers import bind_files
from docx import Document

from tender.extract.base import ExtractResult
from tender.extract.run import NoInventoryError, run_extract
from tender.ingest.inventory import (
    DocType,
    DocumentRecord,
    Inventory,
    load_inventory,
    save_inventory,
)
from tender.schema import load_positions
from tender.extract.llm_cells import CellsAnswer

SLUG = "demo"

# Строка заголовков ВОР (та же раскладка, что в tests/test_vor_xlsx.py).
HEADER = (
    "№ пп",
    "Наименование работ",
    "Ед. изм.",
    "Кол-во (объем работ)",
    "Ссылка на чертежи",
    "Формула расчета объемов работ и расхода материалов",
    "Примечание",
)

SECTION = "Раздел 1. Монтажные работы"

# Заголовки таблицы машин и механизмов в книге ВОР.
MACHINE_HEADER = (
    "№ пп",
    "Наименование машин и механизмов",
    "Кол-во",
    "Назначение",
)

# Заголовки таблицы требований Word-документа.
DOCX_HEADER = ("№", "Наименование", "Ед. изм.", "Кол-во", "Примечание")

# Ожидаемая строка заголовков листа «Мат».
MAT_HEADER = (
    "№",
    "Наименование",
    "Ед.",
    "Кол-во",
    "Категория",
    "Группа",
    "Примечание",
    "Источник",
)


def _work_dir(tmp_path: Path) -> Path:
    """Рабочий каталог тендера ``<tmp_path>/work/demo``."""
    return tmp_path / "work" / SLUG


def _write_vor(path: Path) -> Path:
    """Книга ВОР: две работы с формулами и одна неразобранная формула."""
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "ОПУ"
    sheet.append(("Ведомость объемов работ № 1",))
    sheet.append(HEADER)
    sheet.append(tuple(range(1, len(HEADER) + 1)))
    sheet.append((SECTION,))
    sheet.append((1, "Установка клемм", "100 шт", 4.55, "", "Клемма WDU 2,5 - 118 шт.", ""))
    sheet.append((2, "Установка клемм", "100 шт", 4.55, "", "Клемма WDU 2,5 - 20 шт.", ""))
    sheet.append((3, "Установка короба", "100 шт", 2.0, "", "Короб металл. 10х10 - 12 м", ""))
    sheet.append((4, "Прочие работы", "100 шт", 1.0, "", "Материалы по месту", ""))
    path.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(path)
    return path


def _write_docx(path: Path) -> Path:
    """Word-документ с позиционной таблицей и таблицей машин и механизмов."""
    document = Document()
    table = document.add_table(rows=3, cols=len(DOCX_HEADER))
    for col_index, value in enumerate(DOCX_HEADER):
        table.cell(0, col_index).text = value
    for col_index, value in enumerate(("1", "Шкаф ШЭ", "шт", "2", "")):
        table.cell(1, col_index).text = value
    for col_index, value in enumerate(("2", "Клемма WDU 2,5", "шт", "118", "")):
        table.cell(2, col_index).text = value

    machines = document.add_table(rows=3, cols=len(MACHINE_HEADER))
    for col_index, value in enumerate(MACHINE_HEADER):
        machines.cell(0, col_index).text = value
    for col_index, value in enumerate(("1", "Кран-балка 5 т", "2", "монтаж конструкций")):
        machines.cell(1, col_index).text = value
    for col_index, value in enumerate(("2", "Бетононасос", "1", "подача бетона")):
        machines.cell(2, col_index).text = value

    path.parent.mkdir(parents=True, exist_ok=True)
    document.save(path)
    return path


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


def _make_work(tmp_path: Path) -> Path:
    """Рабочий каталог с файлами документов и описью."""
    wd = _work_dir(tmp_path)
    _write_vor(wd / "files" / "ВОР" / "ВОР 1.xlsx")
    _write_docx(wd / "files" / "ТЧЗД.docx")
    (wd / "files" / "Прочее.txt").write_text("Справка")
    inventory = Inventory(
        tender=SLUG,
        created_at=datetime(2024, 1, 1, 12, 0, 0),
        documents=[
            _record("ВОР/ВОР 1.xlsx", ".xlsx", DocType.VOR, True),
            _record("ТЧЗД.docx", ".docx", DocType.TECH_PART, True),
            _record("Прочее.txt", ".txt", DocType.UNKNOWN, False),
        ],
    )
    bind_files(wd, inventory.documents)
    save_inventory(inventory, wd / "inventory.json")
    return wd


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Каталог данных во ``tmp_path`` и подготовленный рабочий каталог тендера."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    return _make_work(tmp_path)


def test_llm_quantities_saved_from_excel(work: Path) -> None:
    """Из сложной ячейки в JSON попадают только подтверждённые количества."""
    path = work / "files" / "ВОР" / "ВОР 1.xlsx"
    book = openpyxl.load_workbook(path)
    book.active["F8"] = "Кабель силовой =120 м; Труба стальная =12,5 м"
    book.save(path)
    book.close()
    inventory = load_inventory(work / "inventory.json")
    bind_files(work, inventory.documents)
    save_inventory(inventory, work / "inventory.json")

    class FakeCells:
        def extract_json(self, system, user, schema, model_cls):
            assert "Кабель силовой =120 м" in user
            return CellsAnswer.model_validate({"items": [{
                "cell_id": "ОПУ!R8",
                "positions": [
                    {"name": "Кабель силовой", "quantity": 120, "unit": "м"},
                    {"name": "Труба стальная", "quantity": 120, "unit": "м"},
                ],
            }]})

    summary = run_extract(SLUG, FakeCells())
    positions = load_positions(work / "positions.json").positions
    assert any(p.name == "Кабель силовой" for p in positions), (
        summary.warnings, summary.llm_calls, [p.name for p in positions]
    )
    cable = next(p for p in positions if p.name == "Кабель силовой")
    pipe = next(p for p in positions if p.name == "Труба стальная")
    assert cable.quantity == 120
    assert pipe.quantity is None
    assert pipe.flags == ["qty_unverified"]
    assert pipe.sources[0].row == 8
    assert "Труба стальная =12,5 м" in pipe.sources[0].snippet
    assert any("не подтверждено" in warning for warning in summary.warnings)


def test_run_extract_saves_all_results(work: Path) -> None:
    """Прогон создаёт positions.json, works.json, machines.json, positions.xlsx и unparsed.md."""
    summary = run_extract(SLUG, None)

    assert summary.positions == 5
    assert summary.per_doc == {"ВОР/ВОР 1.xlsx": 3, "ТЧЗД.docx": 2}
    assert summary.report == [
        "ВОР/ВОР 1.xlsx: 3 позиций",
        "ТЧЗД.docx: 2 позиций",
    ]
    assert summary.hard_cells == 1
    assert summary.unparsed == 1
    assert summary.llm_calls == 0
    assert summary.duration_s >= 0.0
    assert summary.saved == [
        str(work / "positions.json"),
        str(work / "works.json"),
        str(work / "machines.json"),
        str(work / "positions.xlsx"),
        str(work / "unparsed.md"),
        str(work / "dismantled.json"),
        str(work / "leftovers.json"),
        str(work / "extract_report.md"),
    ]

    positions = load_positions(work / "positions.json")
    assert positions.tender == SLUG
    assert positions.origin == "pipeline"
    # Разные строки ВОР с одинаковым материалом не суммируются — каждая строка
    # остаётся отдельной позицией с исходным количеством.
    assert [position.name for position in positions.positions] == [
        "Клемма WDU 2,5",
        "Клемма WDU 2,5",
        "Короб металл. 10х10",
        "Шкаф ШЭ",
        "Клемма WDU 2,5",
    ]
    assert [position.quantity for position in positions.positions] == [118, 20, 12, 2, 118]
    assert positions.positions[0].unit == "шт"
    # Каждая позиция из ВОР имеет один источник (свою строку).
    assert len(positions.positions[0].sources) == 1
    assert len(positions.positions[1].sources) == 1
    # Позиция из ТЧЗД.docx не объединена с такой же позицией из ВОР.
    assert positions.positions[3].quantity == 2
    assert positions.positions[3].group is None
    assert positions.positions[4].quantity == 118

    works = json.loads((work / "works.json").read_text(encoding="utf-8"))
    assert [work_item["name"] for work_item in works] == [
        "Установка клемм",
        "Установка клемм",
        "Установка короба",
        "Прочие работы",
    ]

    unparsed = (work / "unparsed.md").read_text(encoding="utf-8")
    assert "Материалы по месту" in unparsed


def test_run_extract_saves_machines(work: Path) -> None:
    """Строки таблиц машин попадают в ``machines.json``, а ``summary.machines`` их считает."""
    summary = run_extract(SLUG, None)

    assert summary.machines == 2
    assert summary.works == 4

    machines = json.loads((work / "machines.json").read_text(encoding="utf-8"))
    assert [machine["name"] for machine in machines] == ["Кран-балка 5 т", "Бетононасос"]
    assert [machine["quantity"] for machine in machines] == [2.0, 1.0]
    assert [machine["purpose"] for machine in machines] == [
        "монтаж конструкций",
        "подача бетона",
    ]
    assert machines[0]["file"] == "ТЧЗД.docx"
    assert machines[0]["table"] == 2
    assert machines[0]["row"] == 2


def test_machines_json_written_when_empty(
    work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Без машин ``machines.json`` всё равно создаётся, но пустым."""
    empty = lambda doc, path, llm=None: ExtractResult()
    monkeypatch.setattr("tender.extract.run.extract_vor", empty)
    monkeypatch.setattr("tender.extract.run.extract_docx", empty)

    summary = run_extract(SLUG, None)

    assert summary.machines == 0
    assert json.loads((work / "machines.json").read_text(encoding="utf-8")) == []


def test_positions_xlsx_sheet_and_header(work: Path) -> None:
    """Книга ``positions.xlsx`` содержит лист «Мат» с точной строкой заголовков."""
    run_extract(SLUG, None)

    workbook = openpyxl.load_workbook(work / "positions.xlsx")
    try:
        assert workbook.sheetnames == ["Мат"]
        sheet = workbook["Мат"]
        assert [cell.value for cell in sheet[1]] == list(MAT_HEADER)
        assert [cell.value for cell in sheet[2]][:3] == [1, "Клемма WDU 2,5", "шт"]
    finally:
        workbook.close()


def test_only_filters_documents(work: Path) -> None:
    """``only`` разбирает указанный документ и пропускает остальные."""
    summary = run_extract(SLUG, None, only="ТЧЗД.docx")
    assert not (work / "positions.json").exists()
    work = Path(summary.saved[0]).parent
    assert work.parent.name == "diagnostics"

    assert summary.per_doc == {"ТЧЗД.docx": 2}
    assert summary.report == ["ТЧЗД.docx: 2 позиций"]
    assert summary.hard_cells == 0
    assert summary.unparsed == 0
    # Устаревший отчёт о неразобранных ячейках удаляется.
    assert not (work / "unparsed.md").exists()

    positions = load_positions(work / "positions.json")
    assert [position.name for position in positions.positions] == [
        "Шкаф ШЭ",
        "Клемма WDU 2,5",
    ]


def test_missing_inventory_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Без ``inventory.json`` прогон сообщает ``NoInventoryError``."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))

    with pytest.raises(NoInventoryError) as error:
        run_extract(SLUG, None)

    assert str(error.value) == str(tmp_path / "work" / SLUG / "inventory.json")


def test_same_material_different_works_not_merged(work: Path) -> None:
    """Две строки ВОР с одинаковым материалом в разных работах — две отдельные позиции.

    Тест проверяет, что позиции из разных работ ведомости объёмов работ не
    суммируются и не объединяются, даже если материал одинаковый. Каждая строка
    ВОР даёт свою позицию с исходным количеством.
    """
    summary = run_extract(SLUG, None, only="ВОР/ВОР 1.xlsx")
    assert not (work / "positions.json").exists()
    work = Path(summary.saved[0]).parent
    assert work.parent.name == "diagnostics"

    positions = load_positions(work / "positions.json")
    # В книге ВОР три строки с формулами: две с "Клемма WDU 2,5" (разные работы)
    # и одна с "Короб металл. 10х10". Все три остаются как есть.
    assert len(positions.positions) == 3
    assert [position.name for position in positions.positions] == [
        "Клемма WDU 2,5",
        "Клемма WDU 2,5",
        "Короб металл. 10х10",
    ]
    assert [position.quantity for position in positions.positions] == [118, 20, 12]
    # Каждая позиция имеет свой источник (свою строку ВОР).
    assert len(positions.positions[0].sources) == 1
    assert len(positions.positions[1].sources) == 1
    assert positions.positions[0].sources[0].row != positions.positions[1].sources[0].row


def test_exact_duplicate_removed(work: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Точный дубликат (тот же источник, те же значения) удаляется.

    Тест проверяет, что если один и тот же документ даёт две полностью одинаковые
    позиции (тот же файл, лист, строка, имя, количество), то дубликат удаляется
    и остаётся одна позиция.
    """
    # Подменяем extract_vor так, чтобы он возвращал две одинаковые позиции
    # с одинаковыми источниками.
    def fake_extract(doc, path, llm=None):
        from tender.schema import Position, SourceRef

        source = SourceRef(file="ВОР/ВОР 1.xlsx", sheet="ОПУ", row=5)
        pos = Position(
            name="Клемма WDU 2,5",
            unit="шт",
            quantity=118,
            sources=[source],
        )
        return ExtractResult(positions=[pos, pos.model_copy()])

    monkeypatch.setattr("tender.extract.run.extract_vor", fake_extract)
    monkeypatch.setattr("tender.extract.run.extract_docx", lambda doc, path, llm=None: ExtractResult())

    summary = run_extract(SLUG, None)

    positions = load_positions(work / "positions.json")
    # Две одинаковые позиции схлопнулись в одну.
    assert len(positions.positions) == 1
    assert positions.positions[0].name == "Клемма WDU 2,5"
    assert positions.positions[0].quantity == 118
    assert summary.positions == 1


def test_dedup_with_mixed_none_sources(work: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Дубликаты с несколькими источниками (``None`` и ``int`` в полях) схлопываются без ошибки.

    Источники в разных позициях идут в разном порядке, а ``page``/``table`` то
    ``None``, то число: сравнение кортежей между ``None`` и ``int`` раньше
    приводило к ``TypeError``.
    """

    def fake_extract(doc, path, llm=None):
        from tender.schema import Position, SourceRef

        first = SourceRef(file="ВОР/ВОР 1.xlsx", sheet="ОПУ", row=5, page=None, table=None)
        second = SourceRef(file="ВОР/ВОР 1.xlsx", sheet=None, row=None, page=1, table=2)
        pos = Position(
            name="Клемма WDU 2,5",
            unit="шт",
            quantity=118,
            sources=[first, second],
        )
        # Тот же набор источников, но в обратном порядке.
        return ExtractResult(positions=[pos, pos.model_copy(deep=True)])

    monkeypatch.setattr("tender.extract.run.extract_vor", fake_extract)
    monkeypatch.setattr(
        "tender.extract.run.extract_docx", lambda doc, path, llm=None: ExtractResult()
    )

    summary = run_extract(SLUG, None)

    positions = load_positions(work / "positions.json")
    assert len(positions.positions) == 1
    assert positions.positions[0].name == "Клемма WDU 2,5"
    assert len(positions.positions[0].sources) == 2
    assert summary.positions == 1


def test_a8_only_isolated(work, capsys):
    from tender.cli import main
    run_extract(SLUG)
    before = {p: p.read_bytes() for p in work.rglob("*") if p.is_file()}
    for bad in ("нет.pdf", "", "../ТЧЗД.docx", "Прочее.txt"):
        assert main(["extract", "--tender", SLUG, "--only", bad]) == 1
        assert "--only" in capsys.readouterr().err
        assert before == {p: p.read_bytes() for p in work.rglob("*") if p.is_file()}
    summary = run_extract(SLUG, only="ТЧЗД.docx")
    assert summary.positions == 2
    assert all(Path(p).is_relative_to(work / "diagnostics") for p in summary.saved)
    assert all(p.read_bytes() == data for p, data in before.items())
    (work / "files" / "ТЧЗД.docx").unlink()
    with pytest.raises(ValueError):
        run_extract(SLUG, only="ТЧЗД.docx")
    with pytest.raises(ValueError):
        run_extract(SLUG)
    assert (work / "positions.json").read_bytes() == before[work / "positions.json"]


def test_a8_extract_interrupted(work, monkeypatch):
    from tender import safe_store
    run_extract(SLUG)
    before = {p: p.read_bytes() for p in work.iterdir() if p.is_file()}
    (work / "positions.json").write_bytes(b"previous")
    before[work / "positions.json"] = b"previous"
    replace = safe_store.os.replace

    def fail(src, dest):
        if Path(dest).name == "machines.json":
            raise OSError("disk")
        replace(src, dest)

    monkeypatch.setattr(safe_store.os, "replace", fail)
    with pytest.raises(OSError):
        run_extract(SLUG)
    assert before == {p: p.read_bytes() for p in work.iterdir() if p.is_file()}


@pytest.mark.parametrize(
    ("answers", "expected"),
    [((12, 99), None), ((99, 5), None), ((98, 99), None), ((12, 5), 17)],
)
def test_excel_cell_quantities_through_assembly_and_export(work: Path, answers, expected):
    """Неполный итог ВОР остаётся на проверке с обоими источниками."""
    from tender.assemble.pipeline import run_assemble
    from tender.export.result_xlsx import export_result_xlsx

    path = work / "files" / "ВОР" / "ВОР 1.xlsx"
    name = "Кабель силовой"
    texts = [f"{name} =12 м", f"{name} =5 м"]
    book = openpyxl.load_workbook(path)
    book.active["F8"] = texts[0]
    book.active.append((5, "Прочие работы", "шт", 1, "", texts[1], ""))
    book.save(path)
    book.close()
    inventory = load_inventory(work / "inventory.json")
    bind_files(work, inventory.documents)
    save_inventory(inventory, work / "inventory.json")

    class FakeCells:
        def extract_json(self, system, user, schema, model_cls):
            assert all(text in user for text in texts)
            return CellsAnswer.model_validate({"items": [
                {"cell_id": f"ОПУ!R{row}", "positions": [
                    {"name": name, "quantity": n, "unit": "м", "category": "material"}
                ]} for row, n in enumerate(answers, 8)
            ]})

    run_extract(SLUG, FakeCells())
    rows = [p for p in load_positions(work / "positions.json").positions if p.name == name]
    known = [n if n == actual else None for n, actual in zip(answers, (12, 5))]
    assert [row.quantity for row in rows] == known
    run_assemble(SLUG)
    positions = load_positions(work / "result.json").positions
    cable, = [p for p in positions if p.name == name]
    assert cable.quantity == expected
    assert {(s.row, s.snippet) for s in cable.sources} == set(enumerate(texts, 8))
    if expected is None:
        assert "qty_unverified" in cable.flags
        assert "summed" not in cable.flags
        assert "не подтверждён" in cable.note
        assert all(str(n) in cable.note for n in known if n is not None)
        assert not cable.quantity_by_source
    else:
        assert "summed" in cable.flags
        assert "qty_unverified" not in cable.flags

    output = export_result_xlsx(positions, [], [], work / "result.xlsx")
    book = openpyxl.load_workbook(output, data_only=True)
    try:
        material, = [row for row in book["Мат"].values if row[1] == name]
        assert material[3] == expected
        checks = [row for row in book["Проверка"].values if row[0] == name]
        if expected is None:
            check, = checks
            assert check[2] is None
            assert "количество модели не подтверждено" in check[3]
        else:
            assert not checks
    finally:
        book.close()


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("quantities", [(None, None), (7, None), (None, 10), (7, 10), (None,)])
def test_vor_total_is_not_allocated_to_specification_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, quantities: tuple[int | None, ...], reverse: bool
) -> None:
    """Общий итог ВОР можно подставить только единственной строке спецификации."""
    from tender.assemble.pipeline import run_assemble
    from tender.export.result_xlsx import export_result_xlsx
    from tender.schema import QTY_UNALLOCATED, is_supply

    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    wd = _work_dir(tmp_path)
    files = wd / "files"
    files.mkdir(parents=True)
    name = "Кабель силовой ВВГнг 3х4"
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append(HEADER)
    for i, qty in enumerate((7, 10), 1):
        sheet.append((i, "Прокладка кабеля", "м", qty, "", f"{name} — {qty} м", ""))
    book.save(files / "Ведомость.xlsx")
    book.close()

    lines = [(f"Линия {i}", qty) for i, qty in enumerate(quantities, 1)]
    if reverse:
        lines.reverse()
    doc = Document()
    table = doc.add_table(rows=0, cols=len(DOCX_HEADER))
    for cell, label in zip(table.add_row().cells, DOCX_HEADER):
        cell.text = label
    for i, (line, qty) in enumerate(lines, 1):
        values = (str(i), name, "м", "" if qty is None else str(qty), line)
        for cell, value in zip(table.add_row().cells, values):
            cell.text = value
    doc.save(files / "Линии.docx")
    records = [
        _record("Ведомость.xlsx", ".xlsx", DocType.VOR, True),
        _record("Линии.docx", ".docx", DocType.TECH_PART, True),
    ]
    if reverse:
        records.reverse()
    bind_files(wd, records)
    inventory = Inventory(tender=SLUG, created_at=datetime(2024, 1, 1), documents=records)
    save_inventory(inventory, wd / "inventory.json")

    run_extract(SLUG)
    raw = load_positions(wd / "positions.json").positions
    assert [p.quantity for p in raw if p.sources[0].sheet] == [7, 10]
    assert [(p.note, p.quantity) for p in raw if p.sources[0].table] == lines
    run_assemble(SLUG)
    result = load_positions(wd / "result.json").positions
    supply = [p for p in result if is_supply(p)]
    expected = lines if len(lines) > 1 else [(lines[0][0], 17)]
    assert [(p.note, p.quantity) for p in supply] == expected
    for i, pos in enumerate(supply, 2):
        assert pos.unit == "м"
        assert (QTY_UNALLOCATED in pos.flags) == (pos.quantity is None)
        assert pos.quantity_by_source["Ведомость.xlsx"] == "17 м"
        assert {(s.file, s.row) for s in pos.sources} == {
            ("Линии.docx", i), ("Ведомость.xlsx", 2), ("Ведомость.xlsx", 3)
        }

    output = export_result_xlsx(result, [], [], wd / "result.xlsx")
    book = openpyxl.load_workbook(output, data_only=True)
    try:
        materials = [r for r in book["Мат"].values if isinstance(r[0], int)]
        assert [(r[5], r[3]) for r in materials] == expected
        checks = list(book["Проверка"].values)[1:]
        assert [r[8] for r in checks] == [i for i, (_, q) in enumerate(expected, 2) if q is None]
        for check in checks:
            assert check[2] is None
            assert "общий итог другого документа" in check[3]
            assert "Ведомость.xlsx: 17 м" in check[4]
            assert check[5] == "Линии.docx"
    finally:
        book.close()
