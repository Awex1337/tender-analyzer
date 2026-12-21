"""Разбор спецификаций из PDF правилами (без LLM)."""

from __future__ import annotations

from pathlib import Path

import pytest
from pdf_helpers import draw_table, make_pdf_cyr
from reportlab.pdfgen import canvas

from tender.extract.base import name_similarity
from tender.extract.pdf_spec import TableContext, extract, table_positions
from tender.ingest.inventory import DocumentRecord
from tender.pdf.table import RawTable
from tender.schema import Category

_SPEC_HEADER = ["Поз.", "Обозначение", "Наименование", "Кол.", "Масса ед., кг", "Примечание"]
_WIDTHS = [30.0, 110.0, 180.0, 40.0, 75.0, 80.0]


def _doc(path: Path, pages: int = 1, scan_pages: list[int] | None = None) -> DocumentRecord:
    return DocumentRecord(
        path="raw/spec.pdf",
        ext=".pdf",
        size=path.stat().st_size,
        sha256="0" * 64,
        pages=pages,
        scan_pages=list(scan_pages or []),
    )


def _ctx(**kwargs: object) -> TableContext:
    return TableContext(doc_path="raw/spec.pdf", page=1, table_no=1, **kwargs)


def _raw(rows: list[list[str]], *, ruled: bool = True, gaps: list[float] | None = None,
         caption: str = "") -> RawTable:
    """Таблица со столбцами ГОСТ-спецификации."""
    return RawTable(
        page=1,
        header=_SPEC_HEADER,
        roles={"pos": 0, "mark": 1, "name": 2, "qty": 3, "mass": 4, "note": 5},
        rows=rows,
        ruled=ruled,
        row_gaps=gaps or [],
        caption=caption,
    )


def test_ruled_spec_with_multiline_cell(tmp_path: Path) -> None:
    """Многострочная ячейка в таблице с линиями даёт одну позицию."""

    def draw(c: canvas.Canvas, font: str) -> None:
        draw_table(
            c,
            font,
            20,
            800,
            _WIDTHS,
            [
                _SPEC_HEADER,
                ["1", "", "Кабель контрольный\nКВВГнг(А)-LS 4х1,5", "100", "", "м"],
                ["2", "ГОСТ 8509-93", "Уголок 50х50х5", "12", "3,77", ""],
            ],
        )

    path = make_pdf_cyr(tmp_path / "spec.pdf", [draw])

    result = extract(_doc(path), path)

    assert [p.name for p in result.positions] == [
        "Кабель контрольный КВВГнг(А)-LS 4х1,5",
        "Уголок 50х50х5",
    ]
    cable, angle = result.positions
    assert cable.quantity == 100.0
    assert cable.unit == "м"
    assert cable.note is None
    assert cable.confidence == pytest.approx(0.6)
    assert cable.sources[0].page == 1
    assert cable.sources[0].table == 1
    assert cable.sources[0].row == 1
    assert angle.gost == "ГОСТ 8509-93"
    assert angle.mark is None
    assert angle.characteristics == "Масса ед., кг: 3,77"
    assert result.stats["pages"] == 1
    assert result.stats["tables"] == 1


def test_two_tables_on_sheet(tmp_path: Path) -> None:
    """Две таблицы на листе: позиции обеих, номера таблиц сквозные."""

    def draw(c: canvas.Canvas, font: str) -> None:
        widths = [140.0, 40.0, 40.0]
        draw_table(c, font, 20, 800, widths, [["Наименование", "Кол.", "Ед. изм."], ["Болт М12", "10", "шт"]])
        draw_table(c, font, 320, 800, widths, [["Наименование", "Кол-во", "Ед.изм"], ["Гайка М12", "20", "шт"]])

    path = make_pdf_cyr(tmp_path / "spec.pdf", [draw])

    result = extract(_doc(path), path)

    assert sorted((p.name, p.sources[0].table) for p in result.positions) == [
        ("Болт М12", 1),
        ("Гайка М12", 2),
    ]


def test_dismantling_caption_goes_to_dismantled(tmp_path: Path) -> None:
    """Таблица под подписью о демонтаже не даёт позиций поставки."""

    def draw(c: canvas.Canvas, font: str) -> None:
        c.setFont(font, 11)
        c.drawString(20, 815, "Спецификация демонтируемого оборудования")
        draw_table(c, font, 20, 800, [160.0, 40.0], [["Наименование", "Кол."], ["Разъединитель РЛНД-10", "3"]])

    path = make_pdf_cyr(tmp_path / "spec.pdf", [draw])

    result = extract(_doc(path), path)

    assert result.positions == []
    assert [p.name for p in result.dismantled] == ["Разъединитель РЛНД-10"]


def test_dismantling_by_sheet_title() -> None:
    table = _raw([["1", "", "Шкаф старый", "1", "", ""]])

    result = table_positions(table, _ctx(sheet_title="План демонтажа оборудования"))

    assert result.positions == []
    assert len(result.dismantled) == 1


@pytest.mark.parametrize("ref", ["лист 2", "см. лист 3", "л.2", "листы 2, 3"])
def test_sheet_reference_is_assembly_unit(ref: str) -> None:
    table = _raw([["1", ref, "Узел крепления лотка", "4", "", ""], ["2", "", "Болт М8", "8", "", ""]])

    first, second = table_positions(table, _ctx()).positions

    assert first.mark is None
    assert first.note == "сборочная единица"
    assert first.category == Category.MATERIAL
    assert second.category is None  # категория сборочной единицы не переходит дальше


def test_steel_sheet_is_not_sheet_reference() -> None:
    table = _raw([["1", "Лист 6х100х200", "Пластина", "2", "", ""]])

    (position,) = table_positions(table, _ctx()).positions

    assert position.mark == "Лист 6х100х200"
    assert position.note is None


@pytest.mark.parametrize("gost", ["ГОСТ 8509-93", "ОСТ 36-146-88", "ТУ 3449-001-2010", "СТО 123-2015"])
def test_standard_in_mark_column_goes_to_gost(gost: str) -> None:
    (position,) = table_positions(_raw([["1", gost, "Уголок", "5", "", ""]]), _ctx()).positions

    assert position.gost == gost
    assert position.mark is None


def test_non_numeric_quantity_goes_to_note() -> None:
    table = _raw([["1", "", "Кабель", "по месту", "", ""], ["2", "", "Лоток", "10", "", ""]])

    positions = table_positions(table, _ctx(), None).positions

    assert positions[0].quantity is None
    assert positions[0].note == "по месту"


@pytest.mark.parametrize(
    ("qty", "note", "unit"),
    [("5 шт", "", "шт"), ("5", "м", "м"), ("5", "", None), ("5 м.", "", "м"), ("1 000", "кг", "кг")],
)
def test_unit_sources(qty: str, note: str, unit: str | None) -> None:
    (position,) = table_positions(_raw([["1", "", "Изделие", qty, "", note]]), _ctx()).positions

    assert position.unit == unit
    assert position.note is None


def test_unit_column() -> None:
    table = RawTable(
        page=1,
        header=["Наименование", "Ед. изм.", "Кол-во"],
        roles={"name": 0, "unit": 1, "qty": 2},
        rows=[["Труба", "м.", "12,5"]],
        ruled=True,
    )

    (position,) = table_positions(table, _ctx()).positions

    assert position.unit == "м"
    assert position.quantity == 12.5


def test_group_rows_in_ruled_table() -> None:
    table = _raw(
        [
            ["", "", "Оборудование", "", "", ""],
            ["1", "", "Шкаф ШУ-1", "1", "", ""],
            ["", "", "Кабельные изделия", "", "", ""],
            ["2", "", "Кабель ВВГ 3х2,5", "50", "", "м"],
        ]
    )

    cabinet, cable = table_positions(table, _ctx()).positions

    assert cabinet.group == "Оборудование"
    assert cabinet.section == "Оборудование"
    assert cabinet.category == Category.EQUIPMENT
    assert cable.group == "Кабельные изделия"
    assert cable.category == Category.MATERIAL


def test_continuation_and_group_without_lines() -> None:
    table = _raw(
        [
            ["1", "", "Шкаф распределительный", "1", "", ""],
            ["", "", "навесной IP54", "", "", ""],
            ["", "", "Материалы", "", "", ""],
            ["2", "", "Лента монтажная", "3", "", ""],
        ],
        ruled=False,
        gaps=[14.0, 12.0, 40.0, 14.0],
    )

    cabinet, tape = table_positions(table, _ctx()).positions

    assert cabinet.name == "Шкаф распределительный навесной IP54"
    assert tape.group == "Материалы"
    assert tape.category == Category.MATERIAL


def test_dropped_rows() -> None:
    table = _raw(
        [
            ["1", "2", "3", "4", "5", "6"],
            ["Поз.", "Обозначение", "Наименование", "Кол.", "", ""],
            ["", "", "", "", "", ""],
            ["Изм.", "Кол.уч.", "Лист № док.", "Подп.", "Дата", ""],
            ["1", "", "Хомут", "4", "", ""],
        ]
    )

    result = table_positions(table, _ctx())

    assert [p.name for p in result.positions] == ["Хомут"]


def test_ocr_context_lowers_confidence() -> None:
    (position,) = table_positions(_raw([["1", "", "Хомут", "4", "", ""]]), _ctx(ocr=True)).positions

    assert position.confidence == pytest.approx(0.48)
    assert position.sources[0].ocr is True


def test_scan_page_without_ocr_warns(tmp_path: Path) -> None:
    def draw(c: canvas.Canvas, font: str) -> None:
        c.rect(10, 10, 20, 20, fill=1)

    path = make_pdf_cyr(tmp_path / "spec.pdf", [draw])

    result = extract(_doc(path, scan_pages=[1]), path)

    assert result.warnings == ["raw/spec.pdf: стр. 1 — скан, OCR отключён, страница пропущена"]


@pytest.mark.parametrize(
    ("name", "text", "ok"),
    [
        ("Комплект ЗИП", "Предусмотреть поставку комплекта ЗИП в количестве 1 компл.", True),
        ("Шкаф управления", "Поставка шкафа управления силами заказчика", True),
        ("Насос центробежный", "Предусмотреть поставку комплекта ЗИП", False),
    ],
)
def test_name_similarity_ignores_endings(name: str, text: str, ok: bool) -> None:
    assert (name_similarity(name, text) >= 75) is ok
