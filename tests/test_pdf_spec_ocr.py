"""Разбор сканированных страниц спецификации через распознавание."""

from __future__ import annotations

from pathlib import Path

import pytest
from pdf_helpers import draw_table, make_pdf_cyr, make_scan_pdf
from PIL import Image
from reportlab.pdfgen import canvas

from tender.extract.pdf_spec import extract, iter_pages, page_tables
from tender.ingest.inventory import DocumentRecord
from tender.pdf.layout import Word
from tender.pdf.ocr import OcrPage, OcrUnavailable

#: Заголовки таблицы, которую «распознаёт» FakeOcr.
_HEADER = ["Наименование", "Кол.", "Ед. изм."]

#: Строки той же таблицы.
_ROWS = [["Шкаф ЩРН-1", "2", "шт"], ["Кабель ВВГнг(А)-3х4", "120", "м"]]

#: Левые края столбцов, в пунктах: столбцы разнесены, слова не налезают.
_COLUMNS = [40.0, 240.0, 300.0]


class FakeOcr:
    """Распознавание с заготовленными ответами по номерам страниц."""

    def __init__(self, pages: dict[int, OcrPage | Exception]) -> None:
        self.pages = pages
        self.calls: list[tuple[str, str, int]] = []

    def page(self, path: Path, sha256: str, number: int) -> OcrPage:
        """Вернуть ответ страницы или поднять заготовленное исключение."""
        self.calls.append((str(path), sha256, number))
        answer = self.pages.get(number)
        if isinstance(answer, Exception):
            raise answer
        if answer is None:
            raise OcrUnavailable("распознавание недоступно")
        return answer


def _word(text: str, x0: float, top: float, size: float = 10.0) -> Word:
    """Слово шириной по числу символов (около 5 пунктов на символ)."""
    return Word(text=text, x0=x0, x1=x0 + 5.0 * len(text), top=top, bottom=top + size, size=size)


def _table_words(top: float = 100.0, step: float = 16.0) -> list[Word]:
    """Слова шапки и строк таблицы; слова одной ячейки разбиты по пробелам."""
    words: list[Word] = []
    for row_index, cells in enumerate([_HEADER, *_ROWS]):
        row_top = top + row_index * step
        for column, cell in enumerate(cells):
            x = _COLUMNS[column]
            for part in cell.split():
                words.append(_word(part, x, row_top))
                x += 5.0 * len(part) + 4.0
    return words


def _markdown() -> str:
    """Текст распознавания с таблицей в Markdown."""
    lines = ["| " + " | ".join(_HEADER) + " |", "|---|---|---|"]
    lines.extend("| " + " | ".join(row) + " |" for row in _ROWS)
    return "\n".join(lines) + "\n"


def _doc(scan_pages: list[int], pages: int = 1) -> DocumentRecord:
    """Запись описи документа с указанными страницами-сканами."""
    return DocumentRecord(
        path="raw/spec.pdf",
        ext=".pdf",
        size=1024,
        sha256="0" * 64,
        pages=pages,
        has_text_layer=False,
        scan_pages=scan_pages,
    )


def _text_doc(path: Path, pages: int = 1) -> DocumentRecord:
    """Запись описи документа с текстовым слоем и без страниц-сканов."""
    return DocumentRecord(
        path=str(path),
        ext=".pdf",
        size=path.stat().st_size,
        sha256="0" * 64,
        pages=pages,
        has_text_layer=True,
        scan_pages=[],
    )


def _scan(tmp_path: Path) -> Path:
    """Одностраничный PDF-скан: картинка без текстового слоя."""
    return make_scan_pdf(tmp_path / "scan.pdf", Image.new("RGB", (595, 842), "white"))


def test_scan_page_ocr_words_give_positions(tmp_path: Path) -> None:
    """Слова со скана дают позиции с ``ocr=True`` и уверенностью 0.6 × 0.8."""
    path = _scan(tmp_path)
    ocr = FakeOcr({1: OcrPage(words=_table_words(), text="", engine="tesseract")})

    result = extract(_doc([1]), path, ocr=ocr)

    assert ocr.calls == [(str(path), "0" * 64, 1)]
    assert [position.name for position in result.positions] == ["Шкаф ЩРН-1", "Кабель ВВГнг(А)-3х4"]
    first = result.positions[0]
    assert first.quantity == 2.0
    assert first.unit == "шт"
    assert first.sources[0].ocr is True
    assert first.sources[0].page == 1
    assert first.confidence == pytest.approx(0.48)
    assert result.stats["ocr_pages"] == 1
    assert result.warnings == []


def test_scan_page_ocr_markdown_gives_positions(tmp_path: Path) -> None:
    """Текст распознавания с таблицей Markdown (движок vlm) тоже даёт позиции."""
    path = _scan(tmp_path)
    ocr = FakeOcr({1: OcrPage(words=[], text=_markdown(), engine="vlm")})

    result = extract(_doc([1]), path, ocr=ocr)

    assert [position.name for position in result.positions] == ["Шкаф ЩРН-1", "Кабель ВВГнг(А)-3х4"]
    assert result.positions[0].sources[0].ocr is True
    assert result.positions[0].sources[0].page == 1
    assert result.positions[0].confidence == pytest.approx(0.48)
    assert result.stats["ocr_pages"] == 1


def test_scan_page_ocr_error_warns_and_skips(tmp_path: Path) -> None:
    """Ошибка распознавания: предупреждение, ноль позиций, разбор не падает."""
    path = _scan(tmp_path)
    ocr = FakeOcr({1: OcrUnavailable("tesseract упал")})

    result = extract(_doc([1]), path, ocr=ocr)

    assert result.positions == []
    assert result.stats.get("ocr_pages", 0) == 0
    assert result.warnings == ["raw/spec.pdf: стр. 1 — ошибка OCR (tesseract упал), страница пропущена"]


def test_scan_page_without_ocr_warns(tmp_path: Path) -> None:
    """Скан без распознавания пропускается с предупреждением о скане."""
    path = _scan(tmp_path)

    result = extract(_doc([1]), path)

    assert result.positions == []
    assert result.warnings == ["raw/spec.pdf: стр. 1 — скан, OCR отключён, страница пропущена"]


def test_iter_pages_marks_ocr_pages(tmp_path: Path) -> None:
    """Страница со скана отдаётся с флагом ``ocr`` и разметкой из слов."""
    path = _scan(tmp_path)
    ocr = FakeOcr({1: OcrPage(words=_table_words(), text="", engine="tesseract")})
    stats: dict[str, int] = {}
    warnings: list[str] = []

    pages = list(iter_pages(_doc([1]), path, ocr, warnings, stats))

    assert [page.number for page in pages] == [1]
    assert pages[0].ocr is True
    assert pages[0].layout is not None
    assert pages[0].layout.ocr is True
    assert warnings == []


def test_mixed_document_text_and_scan_pages(tmp_path: Path) -> None:
    """Страница с текстом и страница-скан разбираются вместе."""

    def text_page(c: canvas.Canvas, font: str) -> None:
        draw_table(c, font, 50, 760, [200.0, 60.0, 60.0], [_HEADER, ["Шкаф ЩРН-2", "1", "шт"]])

    def scan_page(c: canvas.Canvas, font: str) -> None:
        c.rect(100, 100, 50, 50, fill=1)

    path = make_pdf_cyr(tmp_path / "mixed.pdf", [text_page, scan_page])
    ocr = FakeOcr({2: OcrPage(words=_table_words(), text="", engine="tesseract")})

    result = extract(_doc([2], pages=2), path, ocr=ocr)

    assert [call[2] for call in ocr.calls] == [2]
    assert result.stats["ocr_pages"] == 1
    assert result.stats["pages"] == 2
    text = [p for p in result.positions if not p.sources[0].ocr]
    scanned = [p for p in result.positions if p.sources[0].ocr]
    assert [p.name for p in text] == ["Шкаф ЩРН-2"]
    assert text[0].confidence == pytest.approx(0.6)
    assert len(scanned) == 2
    assert scanned[0].confidence == pytest.approx(0.48)
    assert [p.sources[0].table for p in result.positions] == [1, 2, 2]


def _image_file(tmp_path: Path) -> Path:
    """Файл растровой картинки ~60 % листа A4 (595×842 pt)."""
    path = tmp_path / "drawing.png"
    Image.new("RGB", (420, 720), "white").save(path)
    return path


def test_image_page_goes_to_ocr(tmp_path: Path) -> None:
    """Картинка на 60 % листа и три слова: страница отдаётся с флагом ``ocr``."""
    image = _image_file(tmp_path)

    def draw(c: canvas.Canvas, font: str) -> None:
        c.drawImage(str(image), 80, 40, width=420, height=720, mask="auto")
        c.setFont(font, 10)
        c.drawString(50, 800, "Шкаф ЩРН 1")

    path = make_pdf_cyr(tmp_path / "drawing.pdf", [draw])
    ocr = FakeOcr({1: OcrPage(words=_table_words(), text="", engine="tesseract")})

    pages = list(iter_pages(_text_doc(path), path, ocr))

    assert [call[2] for call in ocr.calls] == [1]
    assert [page.number for page in pages] == [1]
    assert pages[0].ocr is True
    assert pages[0].layout is not None
    assert pages[0].layout.ocr is True


def test_vector_drawing_page_goes_to_ocr(tmp_path: Path) -> None:
    """Страница из сотен коротких отрезков с десятью словами распознаётся."""

    def draw(c: canvas.Canvas, font: str) -> None:
        # Чертёж из коротких отрезков: текстовый слой есть, но содержимое — линии.
        for index in range(400):
            c.line(50.0 + index % 20 * 20.0, 100.0 + index // 20 * 20.0,
                   60.0 + index % 20 * 20.0, 110.0 + index // 20 * 20.0)
        c.setFont(font, 10)
        for index in range(10):
            c.drawString(50.0, 700.0 - index * 12.0, f"Строка {index + 1}")

    path = make_pdf_cyr(tmp_path / "vector.pdf", [draw])
    ocr = FakeOcr({1: OcrPage(words=_table_words(), text="", engine="tesseract")})

    pages = list(iter_pages(_text_doc(path), path, ocr))

    assert [call[2] for call in ocr.calls] == [1]
    assert pages[0].ocr is True


def test_table_page_does_not_go_to_ocr(tmp_path: Path) -> None:
    """Обычная таблица с текстовым слоем распознаванию не отдаётся."""

    def draw(c: canvas.Canvas, font: str) -> None:
        draw_table(c, font, 50, 760, [200.0, 60.0, 60.0], [_HEADER, *_ROWS])

    path = make_pdf_cyr(tmp_path / "spec.pdf", [draw])
    ocr = FakeOcr({1: OcrPage(words=_table_words(), text="", engine="tesseract")})

    pages = list(iter_pages(_text_doc(path), path, ocr))

    assert ocr.calls == []
    assert pages[0].ocr is False
    assert len(page_tables(pages[0])) == 1


def test_image_page_without_ocr_keeps_text_layer(tmp_path: Path) -> None:
    """Картинка на листе без распознавания: страница остаётся с разметкой текстового слоя."""
    image = _image_file(tmp_path)

    def draw(c: canvas.Canvas, font: str) -> None:
        c.drawImage(str(image), 80, 40, width=420, height=720, mask="auto")
        c.setFont(font, 10)
        c.drawString(50, 800, "Шкаф ЩРН 1")

    path = make_pdf_cyr(tmp_path / "drawing.pdf", [draw])
    warnings: list[str] = []
    stats: dict[str, int] = {}

    pages = list(iter_pages(_text_doc(path), path, warnings=warnings, stats=stats))

    assert pages[0].ocr is False
    assert pages[0].layout is not None
    assert warnings == []
    assert stats["pages"] == 1


def test_image_page_ocr_error_keeps_text_layer(tmp_path: Path) -> None:
    """Ошибка распознавания картинки: предупреждение, страница отдаётся из текстового слоя."""
    image = _image_file(tmp_path)

    def draw(c: canvas.Canvas, font: str) -> None:
        c.drawImage(str(image), 80, 40, width=420, height=720, mask="auto")
        c.setFont(font, 10)
        c.drawString(50, 800, "Шкаф ЩРН 1")

    path = make_pdf_cyr(tmp_path / "drawing.pdf", [draw])
    ocr = FakeOcr({1: OcrUnavailable("tesseract упал")})
    warnings: list[str] = []
    stats: dict[str, int] = {}

    pages = list(iter_pages(_text_doc(path), path, ocr, warnings, stats))

    assert warnings == [f"{path}: стр. 1 — ошибка OCR (tesseract упал), страница пропущена"]
    assert [page.number for page in pages] == [1]
    assert pages[0].ocr is False
    assert pages[0].layout is not None
    assert stats["pages"] == 1
