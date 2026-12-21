"""Разбор сканированных страниц спецификации через распознавание."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from pdf_helpers import make_scan_pdf
from tender.extract.pdf_spec import extract, iter_pages
from tender.ingest.inventory import DocumentRecord
from tender.pdf.layout import Word
from tender.pdf.ocr import OcrPage, OcrUnavailable

#: Заголовки таблицы, которую «распознаёт» FakeOcr.
_HEADER = ["Наименование", "Кол.", "Ед. изм."]

#: Строки той же таблицы.
_ROWS = [["Шкаф ЩРН-1", "2", "шт"], ["Кабель ВВГнг(А)-3х4", "120", "м"]]

#: Левая граница первой колонки таблицы, в пунктах.
_X0 = 40.0

#: Шаг по x между колонками таблицы, в пунктах: слова колонок должны слипаться
#: в одно слово строки разметки, поэтому шаг не больше ширины самой короткой ячейки.
_COL_STEP = 18.0

#: Отступ первой строки сверху, в пунктах.
_TOP = 100.0

#: Межстрочный шаг, в пунктах.
_LINE_STEP = 20.0

#: Высота строки таблицы, в пунктах.
_ROW_HEIGHT = 12.0

#: Ширина листа скана, в пунктах.
_WIDTH = 595.0

#: Высота листа скана, в пунктах.
_HEIGHT = 842.0


class FakeOcr:
    """Клиент распознавания с заготовленными ответами по номерам страниц."""

    def __init__(
        self,
        pages: dict[int, OcrPage | Exception] | None = None,
        default: OcrPage | Exception | None = None,
    ) -> None:
        self.pages = dict(pages or {})
        self.default = default
        self.calls: list[tuple[str, str, int]] = []

    def page(self, path: Path, sha256: str, number: int) -> OcrPage:
        """Вернуть заготовленный ответ страницы или raised заготовленное исключение."""
        self.calls.append((str(path), sha256, number))
        answer = self.pages.get(number, self.default)
        if isinstance(answer, Exception):
            raise answer
        if answer is None:
            raise OcrUnavailable("распознавание недоступно")
        return answer


def _words(text: str, x0: float, top: float, size: float = 10.0) -> Word:
    """Слово таблицы с шириной по числу символов."""
    return Word(
        text=text,
        x0=x0,
        x1=x0 + 6.0 * len(text),
        top=top,
        bottom=top + size,
        size=size,
    )


def _table_words() -> list[Word]:
    """Слова заголовка и строк таблицы: три колонки и три строки.

    Колонки разнесены по x так, чтобы строки не склеивались в одно слово, а
    строки — по y с шагом больше высоты слова, чтобы их не объединяла строка.
    """
    words = [
        _words(cell, _X0 + column * _COL_STEP, _TOP)
        for column, cell in enumerate(_HEADER)
    ]
    for row, values in enumerate(_ROWS):
        top = _TOP + (row + 1) * _LINE_STEP
        words.extend(
            _words(cell, _X0 + column * _COL_STEP, top)
            for column, cell in enumerate(values)
        )
    return words


def _markdown() -> str:
    """Текст распознавания с таблицей в Markdown."""
    lines = ["| " + " | ".join(_HEADER) + " |", "|---|---|---|"]
    lines.extend("| " + " | ".join(row) + " |" for row in _ROWS)
    return "\n".join(lines) + "\n"


def _doc(scan_pages: list[int] | None = None, pages: int = 1) -> DocumentRecord:
    """Запись описи документа с указанными сканированными страницами."""
    return DocumentRecord(
        path="raw/spec.pdf",
        ext=".pdf",
        size=1024,
        sha256="0" * 64,
        pages=pages,
        has_text_layer=not scan_pages,
        scan_pages=list(scan_pages or []),
    )


def _scan(tmp_path: Path) -> Path:
    """Одностраничный PDF-скан: картинка без текстового слоя."""
    image = Image.new("RGB", (595, 842), "white")
    return make_scan_pdf(tmp_path / "scan.pdf", image)


def test_scan_page_ocr_words_give_positions(tmp_path: Path) -> None:
    """Слова, распознанные на скане, дают позиции с ``ocr`` и уверенностью 0.48."""
    path = _scan(tmp_path)
    ocr = FakeOcr({1: OcrPage(words=_table_words(), text="", engine="tesseract")})

    result = extract(_doc(scan_pages=[1]), path, ocr=ocr)

    assert ocr.calls == [(str(path), "0" * 64, 1)]
    assert len(result.positions) == 2
    assert result.positions[0].name == "Шкаф ЩРН-1"
    assert result.positions[0].quantity == 2.0
    assert result.positions[0].unit == "шт"
    assert result.positions[0].sources[0].ocr is True
    assert result.positions[0].confidence == pytest.approx(0.48)
    assert result.stats["ocr_pages"] == 1
    assert result.warnings == []


def test_scan_page_ocr_markdown_gives_positions(tmp_path: Path) -> None:
    """Голый текст распознавания с таблицей Markdown тоже даёт позиции."""
    path = _scan(tmp_path)
    ocr = FakeOcr({1: OcrPage(words=[], text=_markdown(), engine="vlm")})

    result = extract(_doc(scan_pages=[1]), path, ocr=ocr)

    assert len(result.positions) == 2
    assert result.positions[0].name == "Шкаф ЩРН-1"
    assert result.positions[0].sources[0].ocr is True
    assert result.positions[0].confidence == pytest.approx(0.48)
    assert result.stats["ocr_pages"] == 1


def test_scan_page_ocr_error_warns_and_skips(tmp_path: Path) -> None:
    """Ошибка распознавания: предупреждение, ноль позиций, разбор не падает."""
    path = _scan(tmp_path)
    ocr = FakeOcr({1: OcrUnavailable("tesseract упал")})

    result = extract(_doc(scan_pages=[1]), path, ocr=ocr)

    assert result.positions == []
    assert result.stats.get("ocr_pages", 0) == 0
    assert result.warnings == [
        "raw/spec.pdf: стр. 1 — ошибка OCR (tesseract упал), страница пропущена"
    ]


def test_scan_page_without_ocr_warns(tmp_path: Path) -> None:
    """Скан без распознавания пропускается с предупреждением о скане."""
    path = _scan(tmp_path)

    result = extract(_doc(scan_pages=[1]), path)

    assert result.positions == []
    assert result.warnings == [
        "raw/spec.pdf: стр. 1 — скан, OCR отключён, страница пропущена"
    ]


def test_iter_pages_counts_ocr_pages(tmp_path: Path) -> None:
    """Каждая распознанная страница помечена флагом ``ocr`` и учтена в статистике."""
    path = _scan(tmp_path)
    ocr = FakeOcr({1: OcrPage(words=_table_words(), text="", engine="tesseract")})
    stats: dict[str, int] = {}
    warnings: list[str] = []

    pages = list(iter_pages(_doc(scan_pages=[1]), path, ocr, warnings, stats))

    assert [page.number for page in pages] == [1]
    assert pages[0].ocr is True
    assert pages[0].layout is not None
    assert stats["pages"] == 1
    assert warnings == []


def test_mixed_document_text_and_scan_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Текстовая страница и скан разбираются вместе: позиции с обеих страниц."""
    from tender.extract import pdf_spec
    from tender.pdf.layout import PageLayout

    path = _scan(tmp_path)
    ocr = FakeOcr({2: OcrPage(words=_table_words(), text="", engine="tesseract")})
    layout = PageLayout(
        number=1,
        words=_table_words(),
        rules=[],
        width=_WIDTH,
        height=_HEIGHT,
        needs_encoding_fix=False,
    )

    def fake_iter_pages(doc: DocumentRecord, file: Path, client: Any = None) -> Any:
        """Первая страница отдаётся текстовой разметкой, остальные — по-настоящему."""
        for page in pdf_spec.iter_pages(doc, file, client):
            if page.number == 1:
                yield pdf_spec.PageData(number=1, layout=layout, ocr=False)
            else:
                yield page

    monkeypatch.setattr(pdf_spec, "iter_pages", fake_iter_pages)

    doc = _doc(scan_pages=[2], pages=2)
    result = extract(doc, path, ocr=ocr)

    assert result.stats["ocr_pages"] == 1
    assert any(position.sources[0].ocr for position in result.positions)
    assert any(not position.sources[0].ocr for position in result.positions)
    assert result.positions[0].confidence == pytest.approx(0.6)
    assert result.positions[-1].confidence == pytest.approx(0.48)
