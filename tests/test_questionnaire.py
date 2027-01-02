"""Тесты разбора опросного листа (карты заказа) на синтетических PDF."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pdf_helpers import draw_table, make_pdf_cyr, make_scan_pdf
from PIL import Image
from reportlab.pdfgen import canvas

from tender.extract.questionnaire import extract, parse_heading
from tender.ingest.inventory import DocumentRecord
from tender.llm.client import LLMUnavailable
from tender.schema import Category


class FakeLLM:
    """Клиент LLM: отвечает одним заготовленным объектом или ошибкой."""

    def __init__(self, items: list[dict[str, Any]] | None = None, error: Exception | None = None) -> None:
        self.items = list(items or [])
        self.error = error
        self.calls = 0

    def extract_json(self, system: str, user: str, schema: dict, model_cls: type) -> Any:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return model_cls.model_validate(self.items[0] if self.items else {})


# Заголовок и количество для страницы с основной позицией.
_HEADING = "Карта заказа шкафа ШЗ 1234 001"
_QTY_LINE = "Количество: 2 шт"

# Колонки таблицы дополнения.
_COLUMNS = [120.0, 60.0, 60.0]


def _doc(path: Path, scan_pages: list[int] | None = None) -> DocumentRecord:
    """Запись описи для PDF ``path``: число страниц берётся из файла."""
    import pdfplumber

    with pdfplumber.open(path) as pdf:
        pages = len(pdf.pages)
    return DocumentRecord(
        path=str(path),
        ext=".pdf",
        size=path.stat().st_size,
        sha256="0" * 64,
        pages=pages,
        scan_pages=list(scan_pages or []),
    )


def _page(line: str, qty_line: str | None = _QTY_LINE):
    """Функция отрисовки страницы: заголовок и строка количества."""

    def draw(c: canvas.Canvas, font: str) -> None:
        c.setFont(font, 12)
        c.drawString(50, 780, line)
        if qty_line is not None:
            c.setFont(font, 10)
            c.drawString(50, 760, qty_line)

    return draw


def _table_page():
    """Функция отрисовки страницы с заголовком и таблицей дополнения."""

    def draw(c: canvas.Canvas, font: str) -> None:
        c.setFont(font, 12)
        c.drawString(50, 780, _HEADING)
        draw_table(
            c,
            font,
            50.0,
            740.0,
            _COLUMNS,
            [
                ["Наименование", "Кол.", "Ед."],
                ["Кабель ВВГнг(А)-3х4", "120", "м"],
                ["Лоток кабельный 200х100", "15", "м"],
            ],
        )

    return draw


def test_heading_and_quantity_from_text(tmp_path: Path) -> None:
    """Заголовок даёт одну позицию с количеством 2 и единицей «шт»."""
    path = make_pdf_cyr(tmp_path / "card.pdf", [_page(_HEADING)])

    result = extract(_doc(path), path)

    assert len(result.positions) == 1
    position = result.positions[0]
    assert position.name == "Шкафа ШЗ 1234 001"
    assert position.quantity == 2.0
    assert position.unit == "шт"
    assert position.category is Category.EQUIPMENT
    assert position.confidence == 0.7
    assert position.sources[0].snippet == _HEADING
    assert position.sources[0].page == 1
    assert result.warnings == []


def test_quantity_without_unit_stays_none(tmp_path: Path) -> None:
    """Если после числа единицы нет, единица измерения не выдумывается."""
    path = make_pdf_cyr(tmp_path / "card.pdf", [_page(_HEADING, "Количество: 2")])

    result = extract(_doc(path), path)

    assert len(result.positions) == 1
    assert result.positions[0].quantity == 2.0
    assert result.positions[0].unit is None


def test_completion_table_rows_added(tmp_path: Path) -> None:
    """Таблица дополнения даёт строки наряду с основной позицией."""
    path = make_pdf_cyr(tmp_path / "card.pdf", [_table_page()])

    result = extract(_doc(path), path)

    names = [position.name for position in result.positions]
    assert names[0] == "Шкафа ШЗ 1234 001"
    assert any("Кабель ВВГнг(А)-3х4" in name for name in names)
    assert any("Лоток" in name for name in names)


def test_parse_heading_spellings() -> None:
    """Разбор заголовка: номер, предлоги, множественное число и мусор."""
    assert parse_heading("Карта заказа шкафа ШЗ 1234 001") == "Шкафа ШЗ 1234 001"
    assert parse_heading("ОПРОСНЫЙ ЛИСТ № 3 на комплект КИ-10") == "Комплект КИ-10"
    assert (
        parse_heading("Опросный лист для заказа трансформатора ТМГ-400")
        == "Трансформатора ТМГ-400"
    )
    assert parse_heading("Карта заказа: Щит освещения ЩО-1") == "Щит освещения ЩО-1"
    assert parse_heading("Опросные листы") is None
    assert parse_heading("Количество: 2 шт") is None


def test_llm_name_accepted_when_present_in_text(tmp_path: Path) -> None:
    """Без заголовка наименование из LLM принимается, если оно есть в тексте."""
    path = make_pdf_cyr(
        tmp_path / "card.pdf", [_page("Шкаф ШЗ 1234 001", "Количество: 2 шт")]
    )
    llm = FakeLLM(
        items=[{"name": "Шкаф ШЗ 1234 001", "quantity": None}],
    )

    result = extract(_doc(path), path, llm=llm)

    assert len(result.positions) == 1
    assert result.positions[0].name == "Шкаф ШЗ 1234 001"
    assert result.positions[0].quantity == 2.0
    assert result.stats["llm_calls"] == 1


def test_llm_name_absent_from_text_dropped(tmp_path: Path) -> None:
    """Наименование, которого нет в тексте страницы, отбрасывается."""
    path = make_pdf_cyr(
        tmp_path / "card.pdf", [_page("Шкаф ШЗ 1234 001", "Количество: 2 шт")]
    )
    llm = FakeLLM(
        items=[{"name": "Трансформатор ТМГ-400", "quantity": None}],
    )

    result = extract(_doc(path), path, llm=llm)

    assert llm.calls == 1
    assert result.positions == []
    assert result.warnings == [f"{path}: опросный лист — не найдено ни наименование, ни таблица"]


def test_llm_quantity_not_in_text_rejected(tmp_path: Path) -> None:
    """Количество из ответа LLM отклоняется, если числа нет в тексте."""
    path = make_pdf_cyr(tmp_path / "card.pdf", [_page(_HEADING, "Количество: 2 шт")])
    llm = FakeLLM(items=[{"name": None, "quantity": 7.0}])

    result = extract(_doc(path), path, llm=llm)

    assert len(result.positions) == 1
    assert result.positions[0].quantity == 2.0


def test_heading_without_quantity_and_without_llm_keeps_position(tmp_path: Path) -> None:
    """Заголовок есть, строки «Количество» нет и LLM не задан: позиция с quantity=None."""
    path = make_pdf_cyr(tmp_path / "card.pdf", [_page(_HEADING, None)])

    result = extract(_doc(path), path)

    assert len(result.positions) == 1
    assert result.positions[0].name == "Шкафа ШЗ 1234 001"
    assert result.positions[0].quantity is None
    assert result.positions[0].unit is None


def test_llm_quantity_absent_from_text_cleared(tmp_path: Path) -> None:
    """Количество 7.0 из ответа LLM, которого нет в тексте, обнуляется."""
    path = make_pdf_cyr(tmp_path / "card.pdf", [_page(_HEADING, None)])
    llm = FakeLLM(items=[{"name": None, "quantity": 7.0}])

    result = extract(_doc(path), path, llm=llm)

    assert len(result.positions) == 1
    assert result.positions[0].quantity is None
    assert result.positions[0].unit is None


def test_llm_quantity_present_in_text_accepted(tmp_path: Path) -> None:
    """Количество из ответа LLM принимается, когда число встречается в тексте."""
    path = make_pdf_cyr(tmp_path / "card.pdf", [_page(_HEADING, "Объём: 5 шт")])
    llm = FakeLLM(items=[{"name": None, "quantity": 5.0}])

    result = extract(_doc(path), path, llm=llm)

    assert len(result.positions) == 1
    assert result.positions[0].quantity == 5.0


def test_llm_error_warns_and_keeps_heading_position(tmp_path: Path) -> None:
    """Ошибка LLM даёт предупреждение, но позиция из заголовка сохраняется."""

    class ErrorLLM:
        """Клиент, который всегда сообщает о недоступности модели."""

        def __init__(self) -> None:
            self.calls = 0

        def extract_json(self, system: str, user: str, schema: dict, model_cls: type) -> Any:
            self.calls += 1
            raise LLMUnavailable("нет ключа")

    path = make_pdf_cyr(tmp_path / "card.pdf", [_page(_HEADING, None)])
    llm = ErrorLLM()

    result = extract(_doc(path), path, llm=llm)

    assert llm.calls == 1
    assert len(result.positions) == 1
    assert result.positions[0].name == "Шкафа ШЗ 1234 001"
    assert result.positions[0].quantity is None
    assert result.warnings == [f"{path}: опросный лист — LLM: нет ключа"]


def test_nothing_found_gives_warning(tmp_path: Path) -> None:
    """Страница без заголовка и таблиц даёт ровно одно предупреждение."""
    path = make_pdf_cyr(tmp_path / "card.pdf", [_page("Паспорт изделия", None)])

    result = extract(_doc(path), path)

    assert result.positions == []
    assert result.warnings == [
        f"{path}: опросный лист — не найдено ни наименование, ни таблица"
    ]


def test_scan_page_uses_ocr_and_lowers_confidence(tmp_path: Path) -> None:
    """Скан без текстового слоя читается через OCR, уверенность × 0.8."""
    from tender.pdf.layout import Word
    from tender.pdf.ocr import OcrPage

    def line(text: str, top: float) -> list[Word]:
        words, x = [], 50.0
        for part in text.split():
            words.append(Word(text=part, x0=x, x1=x + 6.0 * len(part), top=top, bottom=top + 10.0))
            x += 6.0 * len(part) + 5.0
        return words

    class FakeOcr:
        """OCR-заглушка: слова заголовка и строки количества."""

        def __init__(self) -> None:
            self.calls = 0

        def page(self, path: Path, sha256: str, number: int) -> OcrPage:
            self.calls += 1
            words = line(_HEADING, 60.0) + line(_QTY_LINE, 80.0)
            return OcrPage(words=words, text="", engine="tesseract")

    image = Image.new("RGB", (595, 842), "white")
    path = make_scan_pdf(tmp_path / "scan.pdf", image)
    ocr = FakeOcr()

    result = extract(_doc(path, scan_pages=[1]), path, ocr=ocr)

    assert ocr.calls == 1
    assert len(result.positions) == 1
    assert result.positions[0].name == "Шкафа ШЗ 1234 001"
    assert result.positions[0].quantity == 2.0
    assert result.positions[0].unit == "шт"
    assert result.positions[0].confidence == pytest.approx(0.7 * 0.8)
    assert result.positions[0].sources[0].ocr is True


def test_quantity_obem_zakaza(tmp_path: Path) -> None:
    """«Объем заказа» и «Объём заказа» распознаются как количество."""
    # «Объем заказа 4 шкафа»
    path = make_pdf_cyr(tmp_path / "card1.pdf", [_page(_HEADING, "Объем заказа 4 шкафа")])
    result = extract(_doc(path), path)
    assert result.positions[0].quantity == 4.0

    # «Объём заказа: 2 комплекта»
    path = make_pdf_cyr(tmp_path / "card2.pdf", [_page(_HEADING, "Объём заказа: 2 комплекта")])
    result = extract(_doc(path), path)
    assert result.positions[0].quantity == 2.0

    # «Количество: 3 шт»
    path = make_pdf_cyr(tmp_path / "card3.pdf", [_page(_HEADING, "Количество: 3 шт")])
    result = extract(_doc(path), path)
    assert result.positions[0].quantity == 3.0


def test_heading_on_separate_line(tmp_path: Path) -> None:
    """Заголовок на отдельной строке, наименование на следующей."""
    def draw(c: canvas.Canvas, font: str) -> None:
        c.setFont(font, 12)
        c.drawString(50, 780, "Карта заказа")
        c.setFont(font, 10)
        c.drawString(50, 760, "шкафов управления выключателя ШУ-1")

    path = make_pdf_cyr(tmp_path / "card.pdf", [draw])
    result = extract(_doc(path), path)

    assert len(result.positions) == 1
    assert result.positions[0].name == "Шкафов управления выключателя ШУ-1"


def test_heading_on_separate_line_without_quantity(tmp_path: Path) -> None:
    """Заголовок на отдельной строке, строки «Количество» нет: позиция с quantity=None."""

    def draw(c: canvas.Canvas, font: str) -> None:
        c.setFont(font, 12)
        c.drawString(50, 780, "Карта заказа")
        c.setFont(font, 10)
        c.drawString(50, 760, "шкафов управления выключателя ШУ-1")

    path = make_pdf_cyr(tmp_path / "card.pdf", [draw])

    result = extract(_doc(path), path)

    assert len(result.positions) == 1
    assert result.positions[0].name == "Шкафов управления выключателя ШУ-1"
    assert result.positions[0].quantity is None
    assert result.positions[0].unit is None


def test_heading_line_without_subject_gives_warning(tmp_path: Path) -> None:
    """Заголовок без наименования на следующей строке не даёт ни позиции, ни таблицы."""
    path = make_pdf_cyr(tmp_path / "card.pdf", [_page("Карта заказа", None)])

    result = extract(_doc(path), path)

    assert result.positions == []
    assert result.warnings == [
        f"{path}: опросный лист — не найдено ни наименование, ни таблица"
    ]


def test_quantity_too_far_or_next_line(tmp_path: Path) -> None:
    """Число дальше 30 нецифровых символов или на следующей строке не распознаётся."""
    # Число дальше 30 символов.
    path = make_pdf_cyr(
        tmp_path / "card1.pdf",
        [_page(_HEADING, "Количество: " + "x" * 35 + "5 шт")]
    )
    result = extract(_doc(path), path)
    assert result.positions[0].quantity is None

    # Число на следующей строке.
    def draw(c: canvas.Canvas, font: str) -> None:
        c.setFont(font, 12)
        c.drawString(50, 780, _HEADING)
        c.setFont(font, 10)
        c.drawString(50, 760, "Количество:")
        c.drawString(50, 740, "5 шт")

    path = make_pdf_cyr(tmp_path / "card2.pdf", [draw])
    result = extract(_doc(path), path)
    assert result.positions[0].quantity is None


def test_questionnaire_preserves_source_when_over_budget(tmp_path):
    from tender.llm.client import PromptTooLarge

    path = make_pdf_cyr(tmp_path / "card.pdf", [_page(_HEADING, None)])
    result = extract(_doc(path), path, llm=FakeLLM(error=PromptTooLarge()))
    assert result.positions[0].quantity is None
    row, = result.leftovers.rows
    assert row.page == 1 and row.file == str(path) and "1234" in row.text and row.reason
