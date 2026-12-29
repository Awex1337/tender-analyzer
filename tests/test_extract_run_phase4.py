"""Прогон извлечения с документами фазы 4: PDF-спецификации, опросные листы, сканы, текст ТЗ."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest
from record_helpers import bind_files
from docx import Document
from pdf_helpers import draw_table, make_pdf_cyr, make_scan_pdf
from PIL import Image
from reportlab.pdfgen import canvas

from tender.extract.run import run_extract
from tender.ingest.inventory import DocType, DocumentRecord, Inventory, save_inventory
from tender.pdf.layout import Word
from tender.pdf.ocr import OcrPage
from tender.schema import load_positions

SLUG = "demo4"


class FakeOcr:
    """OCR-заглушка: на любой странице «видит» таблицу из двух столбцов."""

    def __init__(self) -> None:
        self.calls: list[int] = []

    def page(self, path: Path, sha256: str, number: int) -> OcrPage:
        self.calls.append(number)
        words = [
            Word(text="Наименование", x0=40, x1=110, top=100, bottom=110),
            Word(text="Кол.", x0=260, x1=280, top=100, bottom=110),
            Word(text="Хомут", x0=40, x1=70, top=120, bottom=130),
            Word(text="40", x0=260, x1=272, top=120, bottom=130),
        ]
        return OcrPage(words=words, text="", engine="tesseract")


def _record(path: str, ext: str, doc_type: DocType, pages: int | None = None,
            scan_pages: list[int] | None = None) -> DocumentRecord:
    return DocumentRecord(
        path=path,
        ext=ext,
        size=0,
        sha256="1" * 64,
        pages=pages,
        scan_pages=list(scan_pages or []),
        doc_type=doc_type,
        relevant=True,
    )


def _make_work(root: Path) -> Path:
    wd = root / "work" / SLUG
    files = wd / "files"

    def spec(c: canvas.Canvas, font: str) -> None:
        widths = [160.0, 40.0, 40.0]
        draw_table(c, font, 20, 760, widths, [["Наименование", "Кол.", "Ед. изм."], ["Лоток кабельный 200х50", "12", "м"]])
        c.setFont(font, 11)
        c.drawString(20, 620, "Спецификация демонтируемого оборудования")
        draw_table(c, font, 20, 605, widths, [["Наименование", "Кол.", "Ед. изм."], ["Изолятор старый", "6", "шт"]])

    def card(c: canvas.Canvas, font: str) -> None:
        c.setFont(font, 12)
        c.drawString(50, 780, "Опросный лист на шкаф ШУ-100")
        c.drawString(50, 760, "Количество: 2 шт")

    make_pdf_cyr(files / "ЧЕРТЕЖИ" / "spec.pdf", [spec])
    make_pdf_cyr(files / "ОЛ" / "card.pdf", [card])
    make_scan_pdf(files / "ЧЕРТЕЖИ" / "scan.pdf", Image.new("RGB", (595, 842), "white"))

    document = Document()
    document.add_paragraph("1. Требования к поставке", style="Heading 1")
    document.add_paragraph("Предусмотреть поставку комплекта ЗИП в количестве 1 компл.")
    (files / "ТЗ").mkdir(parents=True, exist_ok=True)
    document.save(files / "ТЗ" / "tz.docx")

    inventory = Inventory(
        tender=SLUG,
        created_at=datetime(2026, 1, 1),
        documents=[
            _record("ЧЕРТЕЖИ/spec.pdf", ".pdf", DocType.SPEC_DRAWING, pages=1),
            _record("ОЛ/card.pdf", ".pdf", DocType.QUESTIONNAIRE, pages=1),
            _record("ЧЕРТЕЖИ/scan.pdf", ".pdf", DocType.SPEC_DRAWING, pages=1, scan_pages=[1]),
            _record("ТЗ/tz.docx", ".docx", DocType.TECH_PART),
        ],
    )
    bind_files(wd, inventory.documents)
    save_inventory(inventory, wd / "inventory.json")
    return wd


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    return _make_work(tmp_path)


def test_phase4_documents_extracted(work: Path) -> None:
    ocr = FakeOcr()

    summary = run_extract(SLUG, ocr=ocr)

    names = [p.name for p in load_positions(work / "positions.json").positions]
    assert "Лоток кабельный 200х50" in names
    assert "Шкаф ШУ-100" in names
    assert "Хомут" in names
    assert "Изолятор старый" not in names
    dismantled = json.loads((work / "dismantled.json").read_text(encoding="utf-8"))
    assert [item["name"] for item in dismantled] == ["Изолятор старый"]
    assert ocr.calls == [1]
    assert summary.dismantled == 1
    assert summary.ocr_pages == 1
    assert summary.saved[-3:] == [
        str(work / name) for name in ("dismantled.json", "leftovers.json", "extract_report.md")
    ]

    report = (work / "extract_report.md").read_text(encoding="utf-8")
    assert "| документ | страниц | таблиц | позиций | демонтаж | отброшено проверкой | OCR-страниц | вызовов LLM | время, с |" in report
    assert "| ЧЕРТЕЖИ/spec.pdf | 1 | 2 | 1 | 1 | 0 | 0 | 0 |" in report
    assert "| ЧЕРТЕЖИ/scan.pdf | 1 | 1 | 1 | 0 | 0 | 1 | 0 |" in report
    assert "## Предупреждения" in report


def test_without_ocr_scan_is_reported(work: Path) -> None:
    summary = run_extract(SLUG)

    assert summary.ocr_pages == 0
    warning = "ЧЕРТЕЖИ/scan.pdf: стр. 1 — скан, OCR отключён, страница пропущена"
    assert warning in summary.warnings
    assert f"- {warning}" in (work / "extract_report.md").read_text(encoding="utf-8")


def test_only_still_works(work: Path) -> None:
    summary = run_extract(SLUG, only="ОЛ/card.pdf")

    assert list(summary.per_doc) == ["ОЛ/card.pdf"]
    assert summary.positions == 1


def test_tz_text_without_llm_gives_no_positions(work: Path) -> None:
    summary = run_extract(SLUG, only="ТЗ/tz.docx")

    assert summary.positions == 0
