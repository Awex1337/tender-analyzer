"""Работы и машины из локальных смет (придуманные сметы)."""

from __future__ import annotations

from pathlib import Path

import openpyxl
import pytest
from docx import Document
from pdf_helpers import draw_table, make_pdf_cyr
from record_helpers import make_docx, record, word_table

from tender.assemble.cleanup import clean_positions
from tender.extract.base import ExtractResult
from tender.extract.estimate import CodeKind, clean_name, code_kind, extract
from tender.extract.run import is_supported
from tender.ingest.inventory import DocType
from tender.ingest.pipeline import build_inventory
from tender.work_words import JobKind

_HEADER = ["№ п/п", "Обоснование", "Наименование работ и затрат", "Ед. изм.", "Кол-во", "Цена"]
_SHELF = ["1", "ГЭСНм01-01-001-01", "Полка настенная на готовом основании", "100 шт", "0,2", "10"]


def _book(path: Path, rows: list[list[str]], hidden: list[list[str]] | None = None) -> Path:
    book = openpyxl.Workbook()
    for row in rows:
        book.active.append(row)
    if hidden:
        sheet = book.create_sheet("Образец")
        sheet.sheet_state = "hidden"
        for row in hidden:
            sheet.append(row)
    book.save(path)
    return path


def _read(path: Path) -> ExtractResult:
    return extract(record(path.name, DocType.ESTIMATE), path)


def _works(result: ExtractResult) -> list[tuple[str, str | None, float | None]]:
    return [(work.name, work.unit, work.quantity) for work in result.works]


@pytest.mark.parametrize(
    ("code", "kind"),
    [
        ("ГЭСН01-01-001-01", CodeKind.WORK),
        ("ФЕРм 08-02-001-01", CodeKind.WORK),
        ("ТЕРр51-1-1", CodeKind.WORK),
        ("ГЭСНп01-02-003-04", CodeKind.TEST),
        ("ФССЦпг-03-21-01-010", CodeKind.WORK),
        ("ФСБЦ-01.7.01.01-0001", CodeKind.SUPPLY),
        ("ФССЦ-101-0001", CodeKind.SUPPLY),
        ("ТЦ_01.1.01.01_77", CodeKind.SUPPLY),
        ("01.7.03.04-0001", CodeKind.SUPPLY),
        ("91.05.01-017", CodeKind.MACHINE),
        ("Приказ", None),
        ("", None),
    ],
)
def test_code_kind(code: str, kind: CodeKind | None) -> None:
    assert code_kind(code) is kind


@pytest.mark.parametrize(
    "tail", ["(Приказ 1/пр ОТ = 1,2)", "Объем=20/100", "Количество = 4 * 5", "ОЗП=1,2; ЭМ=1,2", "(МАТ=0 к расх.)"]
)
def test_name_is_cut_before_corrections(tail: str) -> None:
    assert clean_name(f"Полка настенная,\nмасса до 5 кг {tail}") == "Полка настенная, масса до 5 кг"


def test_excel_estimate(tmp_path: Path) -> None:
    """Расценки идут в работы, машины складываются, материалы помечены и не потеряны."""
    result = _read(
        _book(
            tmp_path / "b.xlsx",
            [
                ["Локальная смета № 1"],
                ["Ремонт склада"],
                _HEADER,
                ["1", "2", "3", "4", "5", "6"],
                ["Раздел 1. Полки"],
                _SHELF,
                ["", "91.01.01-001", "Тележка ручная", "маш.-ч", "1,5", "3"],
                ["", "01.7.01.01-0001", "Дюбель", "кг", "0,3", "4"],
                ["", "", "Итого прямые затраты", "", "", "17"],
                ["2", "ФСБЦ-02.1.01.01-0001", "Полка стальная", "шт", "20", "100"],
                ["3", "ГЭСНп01-01-001-01", "Проверка замка", "шт", "2", "5"],
                ["", "91.01.01-001", "Тележка ручная", "маш.-ч", "0,5", "3"],
                ["Раздел 2. Демонтажные работы"],
                ["4", "ГЭСНм01-01-001-01", "Полка настенная", "шт", "7", "5"],
                ["", "", "Всего по смете", "", "", "300"],
            ],
        )
    )
    assert _works(result) == [
        ("Полка настенная на готовом основании", "100 шт", 0.2),
        ("Проверка замка", "шт", 2),
        ("Полка настенная", "шт", 7),
    ]
    assert [work.kind for work in result.works] == [kind.value for kind in (JobKind.BUILD, JobKind.TEST, JobKind.DEMOUNT)]
    assert result.works[0].section == "Раздел 1. Полки"
    assert result.works[0].note == "расценка ГЭСНм01-01-001-01"
    assert [(item.name, item.unit, item.quantity) for item in result.machines] == [("Тележка ручная", "маш.-ч", 2)]
    assert [(row.name, row.quantity) for row in result.positions] == [("Дюбель", 0.3), ("Полка стальная", 20)]
    assert "материал расценки: Полка настенная" in result.positions[0].note
    assert not result.leftovers.sheets


def test_total_quantity_column(tmp_path: Path) -> None:
    """Под «Количеством» несколько граф: берётся «всего», а не «на единицу»."""
    header = ["№ п/п", "Обоснование", "Наименование работ и затрат", "Ед.", "Количество", "", "Цена"]
    rows = [header, ["", "", "", "", "на единицу", "всего", ""], ["1", "ГЭСН01-01-001-01", "Окраска стен", "м2", "3", "12", "9"]]
    assert _works(_read(_book(tmp_path / "а.xlsx", rows))) == [("Окраска стен", "м2", 12)]


def test_work_without_number_or_quantity_is_kept(tmp_path: Path) -> None:
    """Расценка без номера или без количества не пропадает."""
    rows = [
        _HEADER,
        _SHELF,
        ["", "ГЭСН01-01-002-01", "Окраска полок", "м2", "4", "9"],
        ["3", "ГЭСН01-01-003-01", "Побелка потолка", "м2", "", "9"],
    ]
    assert _works(_read(_book(tmp_path / "а.xlsx", rows)))[1:] == [("Окраска полок", "м2", 4), ("Побелка потолка", "м2", None)]


def test_addition_names_its_work(tmp_path: Path) -> None:
    """«Добавлять на каждый слой» без основной расценки непонятно, поэтому она названа."""
    rows = [
        _HEADER,
        ["1", "ГЭСН01-01-001-01", "Окраска стен", "м2", "12", "9"],
        ["2", "ГЭСН01-01-001-02", "На каждый следующий слой добавлять", "м2", "24", "9"],
    ]
    assert _read(_book(tmp_path / "а.xlsx", rows)).works[1].note.endswith("дополняет работу: Окраска стен")


def test_correction_without_materials_is_dismantling(tmp_path: Path) -> None:
    """Поправка, которая обнуляет материалы, значит разборку."""
    row = [*_SHELF[:2], "Полка настенная (Приказ 1/пр ОТ = 0,5, МР = 0)", *_SHELF[3:]]
    assert _read(_book(tmp_path / "а.xlsx", [_HEADER, row])).works[0].kind == JobKind.DEMOUNT.value


def test_hidden_sheet_and_unread_estimate_are_reported(tmp_path: Path) -> None:
    """Скрытый лист в работы не идёт, смета без позиций не считается прочитанной; оба видны."""
    result = _read(_book(tmp_path / "а.xlsx", [["Локальная смета № 1"], ["Ремонт"], ["текст"]], [_HEADER, _SHELF]))
    assert not result.works
    assert [bool(sheet.reason) for sheet in result.leftovers.sheets] == [True, True]
    assert "Образец" in [sheet.sheet for sheet in result.leftovers.sheets]


def test_other_tables_are_skipped(tmp_path: Path) -> None:
    """Сводный расчёт и коммерческое предложение работ не дают."""
    summary = [["№ п/п", "Обоснование", "Наименование глав", "Всего"], ["1", "ЛС-1", "Полки", "300"]]
    offer = [["№", "Наименование", "Ед.", "Кол-во"], ["1", "Полка", "шт", "2"]]
    result = _read(_book(tmp_path / "а.xlsx", [*summary, *offer]))
    assert not result.works and not result.positions


def test_pdf_row_continues_on_next_page(tmp_path: Path) -> None:
    """Последняя строка страницы без нижней линии читается, название дописывается со следующей."""
    widths = [35.0, 110.0, 200.0, 50.0, 50.0, 50.0]
    numbers = ["1", "2", "3", "4", "5", "6"]

    def first(c, font: str) -> None:
        c.setFont(font, 9)
        c.drawString(40, 800, "Локальная смета № 1")
        c.drawString(40, 786, "Ремонт склада")
        bottom = draw_table(c, font, 40, 770, widths, [_HEADER, numbers, _SHELF])
        x = 40.0
        for width, text in zip([*widths, 0], ["2", "ГЭСНм01-01-002-01", "Шкаф напольный", "шт", "3", "8", ""], strict=True):
            c.line(x, bottom, x, bottom - 30)
            c.drawString(x + 2, bottom - 12, text)
            x += width

    def second(c, font: str) -> None:
        rest = ["", "", "с двумя дверцами", "", "", ""]
        draw_table(c, font, 40, 800, widths, [rest, ["3", "ГЭСНп01-01-001-01", "Проверка замка", "шт", "2", "5"]])

    result = _read(make_pdf_cyr(tmp_path / "а.pdf", [first, second]))
    assert _works(result) == [
        ("Полка настенная на готовом основании", "100 шт", 0.2),
        ("Шкаф напольный с двумя дверцами", "шт", 3),
        ("Проверка замка", "шт", 2),
    ]
    assert [work.page for work in result.works] == [1, 1, 2]


def test_word_estimate(tmp_path: Path) -> None:
    document = Document()
    document.add_paragraph("Локальный сметный расчет № 1")
    table = document.add_table(rows=0, cols=len(_HEADER))
    for row in (_HEADER, _SHELF):
        for cell, text in zip(table.add_row().cells, row, strict=True):
            cell.text = text
    path = tmp_path / "а.docx"
    document.save(path)
    assert _works(_read(path)) == [("Полка настенная на готовом основании", "100 шт", 0.2)]


def test_supply_is_rejected_with_reason(tmp_path: Path) -> None:
    """Поставка сметы не попадает в перечень, но остаётся среди отброшенных с причиной."""
    rows = [_HEADER, _SHELF, ["2", "ФСБЦ-02.1.01.01-0001", "Полка стальная", "шт", "20", "100"]]
    result = _read(_book(tmp_path / "а.xlsx", rows))
    kept, rejected = clean_positions(result.positions)
    assert kept == []
    assert [item.position.name for item in rejected] == ["Полка стальная"]
    assert "из сметы" in rejected[0].reason


def test_inventory_reads_estimates_for_jobs(tmp_path: Path) -> None:
    """Смета разбирается, но только ради работ и машин."""
    raw = tmp_path / "raw"
    raw.mkdir()
    _book(raw / "Локальная смета.xlsx", [_HEADER, _SHELF])
    make_docx(raw / "Письмо.docx", "Просим рассмотреть")
    found = {item.path: item for item in build_inventory(raw, tmp_path / "work", "t").documents}
    estimate = found["Локальная смета.xlsx"]
    assert estimate.doc_type is DocType.ESTIMATE and estimate.jobs_only and estimate.relevant
    assert not found["Письмо.docx"].relevant
    assert all(is_supported(DocType.ESTIMATE, ext) for ext in (".pdf", ".docx", ".xlsx"))


def _reasons(result: ExtractResult) -> list[tuple[str, str]]:
    """Что попало в «Не разобрано»: текст строки и причина."""
    return [(row.text, row.reason) for row in result.leftovers.rows]


@pytest.mark.parametrize("cost", ["ОТ", "ЭМ", "М", "в т.ч. ОТм", "Затраты труда рабочих", "ОТ (ЗП)"])
@pytest.mark.parametrize("number", ["1", ""])
def test_cost_on_next_page_is_not_a_name(tmp_path: Path, cost: str, number: str) -> None:
    """Страница кончилась позицией: строка затрат со следующей не портит ни шифр, ни название."""
    widths = [35.0, 110.0, 200.0, 50.0, 50.0, 50.0]

    def first(c, font: str) -> None:
        draw_table(c, font, 40, 800, widths, [_HEADER, ["1", "2", "3", "4", "5", "6"], _SHELF])

    def second(c, font: str) -> None:
        draw_table(c, font, 40, 800, widths, [["", number, cost, "", "", "7"], ["", "", "Всего по позиции", "", "", "9"]])

    result = _read(make_pdf_cyr(tmp_path / "а.pdf", [first, second]))
    assert _works(result) == [("Полка настенная на готовом основании", "100 шт", 0.2)]
    assert result.works[0].code == _SHELF[1]


@pytest.mark.parametrize(
    "row",
    [
        ["2", "ФСБЦ-02.1.01.01-0001", "Полка стальная", "шт", "2,5 (расчёт)", "9"],
        ["", "01.7.01.01-0001", "Полка стальная", "кг", "по факту", "9"],
        ["", "", "Полка стальная", "шт", "2", "9"],
        ["п.7", "", "Полка стальная", "шт", "2", "9"],
        ["2", "", "Полка стальная", "шт", "по факту", "9"],
        ["", "91.01.01-001", "Полка стальная", "маш.-ч", "по факту", "9"],
    ],
)
@pytest.mark.parametrize("place", [1, 2])
def test_unclear_row_is_shown(tmp_path: Path, row: list[str], place: int) -> None:
    """Строка без шифра или без числа видна в «Не разобрано», где бы она ни стояла."""
    rows = [_HEADER, _SHELF]
    rows.insert(place, row)
    result = _read(_book(tmp_path / "а.xlsx", rows))
    assert len(result.works) == 1 and not result.positions and not result.machines
    assert [("Полка стальная" in text, bool(reason)) for text, reason in _reasons(result)] == [(True, True)]
    assert result.leftovers.rows[0].table_read


def test_work_with_written_amount_keeps_it(tmp_path: Path) -> None:
    """Расценка с количеством «по факту» остаётся работой, а запись видна в примечании."""
    row = [*_SHELF[:4], "по факту", "10"]
    work = _read(_book(tmp_path / "а.xlsx", [_HEADER, row])).works[0]
    assert work.quantity is None and work.note.endswith("количество в смете: по факту")


def test_costs_and_totals_are_not_shown(tmp_path: Path) -> None:
    """Затраты труда, проценты и итоги строками перечня не бывают."""
    rows = [
        _HEADER,
        _SHELF,
        ["", "1", "ОТ", "", "", "10"],
        ["", "", "Затраты труда рабочих", "чел.-ч", "3", ""],
        ["", "Пр/1", "НР Полки", "%", "90", "5"],
        ["", "", "Итого по разделу", "", "3", "5"],
    ]
    assert not _read(_book(tmp_path / "а.xlsx", rows)).leftovers.rows


def test_small_number_from_excel(tmp_path: Path) -> None:
    rows = [_HEADER, _SHELF, ["", "01.7.01.01-0001", "Лак", "т", 0.0000051, "9"]]
    assert _read(_book(tmp_path / "а.xlsx", rows)).positions[0].quantity == 0.0000051


def test_plain_name_column(tmp_path: Path) -> None:
    """Графа «Наименование»: смету узнают по шифрам расценок, строки до них не теряются."""
    header = ["№", "Шифр", "Наименование", "Ед. изм.", "Кол-во", "Цена"]
    result = _read(_book(tmp_path / "а.xlsx", [header, ["1", "", "Дюбель", "кг", "3", "9"], ["2", *_SHELF[1:]]]))
    assert _works(result) == [("Полка настенная на готовом основании", "100 шт", 0.2)]
    assert ["Дюбель" in text for text, _ in _reasons(result)] == [True]


def test_file_without_estimate_rows_is_shown(tmp_path: Path) -> None:
    """Из файла не прочитано ничего: он виден, даже если заголовка сметы нет."""
    header = ["№", "Шифр", "Наименование", "Ед. изм.", "Кол-во", "Цена"]
    result = _read(_book(tmp_path / "а.xlsx", [header, ["1", "П-1", "Полка", "шт", "3", "9"]]))
    assert not result.works and not result.positions
    assert len(result.leftovers.sheets) == 1


def test_unknown_header_with_codes_is_shown(tmp_path: Path) -> None:
    """Графы не узнаны, но в строках стоят расценки: лист виден, даже если другой прочитан."""
    path = _book(tmp_path / "а.xlsx", [_HEADER, _SHELF])
    book = openpyxl.load_workbook(path)
    sheet = book.create_sheet("Вторая")
    sheet.append(["Поз.", "Норма", "Работа", "Объём"])
    sheet.append(["1", "ГЭСН01-01-001-01", "Окраска стен", "4"])
    book.save(path)
    result = _read(path)
    assert len(result.works) == 1
    assert [item.sheet for item in result.leftovers.sheets] == ["Вторая"]


@pytest.mark.parametrize("number", ["2", ""])
def test_unknown_machine_hours_prevent_partial_total(tmp_path, number):
    doc = Document()
    known = ["1", "91.01.01-001", "Тележка ручная", "маш.-ч", "3", "30"]
    unknown = [number, *known[1:4], "" if number else "6", ""]
    table = word_table(doc, _HEADER, known, unknown)
    if not number:
        row = table.rows[2]._tr
        row.remove(row.tc_lst[-1])
    path = tmp_path / "hours.docx"
    doc.save(path)
    result = _read(path)
    machine, = result.machines
    assert machine.quantity is None
    assert sorted([machine.row, *(s.row for s in machine.extra_sources)]) == [2, 3]
    assert any("итог неизвестен" in w for w in result.warnings)


@pytest.mark.parametrize("number", ["", "1"])
def test_empty_machine_amount_does_not_create_service_items(tmp_path, number):
    doc = Document()
    word_table(
        doc, _HEADER,
        ("", "", "", "", "", ""),
        _HEADER,
        (number, "91.01.01-001", "Итого по разделу", "маш.-ч", "", ""),
        (number, "91.01.01-001", "Эксплуатация машин", "руб.", "", ""),
        (number, "91.01.01-001", "", "маш.-ч", "", ""),
    )
    path = tmp_path / "service.docx"
    doc.save(path)
    result = _read(path)
    assert not result.machines
    assert not any("итог неизвестен" in w for w in result.warnings)
