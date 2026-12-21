"""Стирание линий таблиц перед OCR и разбор скана настоящим tesseract."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from pdf_helpers import draw_table, make_pdf_cyr, make_scan_pdf
from PIL import Image, ImageDraw
from reportlab.pdfgen import canvas

from tender.config import OcrSettings
from tender.extract.pdf_spec import TableContext, extract, table_positions
from tender.ingest.inventory import DocumentRecord
from tender.pdf.layout import Word, group_rows
from tender.pdf.ocr import CachedOcr, TesseractOcr, remove_lines, render_page
from tender.pdf.table import RawTable


def test_remove_lines_erases_grid_and_returns_rules() -> None:
    image = Image.new("RGB", (400, 200), "white")
    draw = ImageDraw.Draw(image)
    draw.line([(20, 50), (380, 50)], fill="black", width=2)
    draw.line([(20, 150), (380, 150)], fill="black", width=2)
    draw.line([(100, 40), (100, 160)], fill="black", width=1)
    draw.rectangle([(200, 90), (206, 110)], fill="black")  # короткий штрих — не линия

    clean, h_rules, v_rules = remove_lines(image, scale=2.0)

    pixels = clean.load()
    assert pixels[50, 50] == 255
    assert pixels[100, 100] == 255
    assert pixels[203, 100] == 0
    assert sorted(round(rule.top) for rule in h_rules) == [25, 75]
    assert h_rules[0].x0 == pytest.approx(10.0, abs=0.6)
    assert h_rules[0].x1 == pytest.approx(190.0, abs=0.6)
    assert [round(rule.x0) for rule in v_rules] == [50]
    assert v_rules[0].top == pytest.approx(20.0, abs=0.6)


def test_group_rows_by_vertical_overlap() -> None:
    digit = Word(text="2", x0=60, x1=66, top=100.0, bottom=110.0)
    lower = Word(text="лист", x0=40, x1=58, top=103.0, bottom=110.0)
    next_line = Word(text="узел", x0=40, x1=58, top=115.0, bottom=125.0)

    rows = group_rows([digit, next_line, lower])

    assert [[w.text for w in row] for row in rows] == [["лист", "2"], ["узел"]]


@pytest.mark.parametrize(("unit", "expected"), [("M", "м"), ("КГ", "кг"), ("Kr", "кг"), ("ШТ.", "шт")])
def test_ocr_lookalike_units(unit: str, expected: str) -> None:
    table = RawTable(
        page=1,
        header=["Наименование", "Кол.", "Ед. изм."],
        roles={"name": 0, "qty": 1, "unit": 2},
        rows=[["Изделие", "3", unit]],
        ruled=True,
    )

    (position,) = table_positions(table, TableContext(doc_path="a.pdf", page=1, table_no=1)).positions

    assert position.unit == expected


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="tesseract не установлен")
def test_real_tesseract_reads_scanned_spec(tmp_path: Path) -> None:
    """Сквозная проверка: таблица с сеткой, превращённая в картинку, читается OCR."""
    header = ["Поз.", "Обозначение", "Наименование", "Кол.", "Примечание"]
    rows = [
        header,
        ["1", "ГОСТ 8509-93", "Уголок 50х50х5", "12", "кг"],
        ["2", "", "Кабель контрольный КВВГнг 4х1,5", "100", "м"],
        ["3", "лист 2", "Узел крепления лотка", "4", ""],
    ]

    def draw(c: canvas.Canvas, font: str) -> None:
        draw_table(c, font, 30, 780, [30, 120, 210, 40, 90], rows, row_height=18, font_size=10)

    vector = make_pdf_cyr(tmp_path / "vector.pdf", [draw])
    image, _ = render_page(vector, 1, 200)
    scan = make_scan_pdf(tmp_path / "scan.pdf", image)
    settings = OcrSettings()
    ocr = CachedOcr(TesseractOcr(settings), tmp_path / "cache", settings)
    doc = DocumentRecord(path="scan.pdf", ext=".pdf", size=1, sha256="9" * 64, pages=1, scan_pages=[1])

    result = extract(doc, scan, ocr=ocr)

    by_name = {p.name: p for p in result.positions}
    assert by_name["Уголок 50х50х5"].quantity == 12
    assert by_name["Уголок 50х50х5"].gost == "ГОСТ 8509-93"
    assert by_name["Кабель контрольный КВВГнг 4х1,5"].unit == "м"
    assert by_name["Узел крепления лотка"].note == "сборочная единица"
    assert all(p.sources[0].ocr for p in result.positions)
