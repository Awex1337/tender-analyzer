"""Тесты разбора опросного листа (карты заказа) на синтетических PDF."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PIL import Image
from reportlab.pdfgen import canvas

from tender.extract.questionnaire import extract, parse_heading
from tender.ingest.inventory import DocumentRecord
from tender.llm.client import LLMUnavailable
from tender.schema import Category

from pdf_helpers import draw_table, make_pdf_cyr, make_scan_pdf
from test_llm_cells import FakeLLM

# Заголовок и количество для страницы с основной позицией.
_HEADING = "Карта заказа шкафа ШЗ 1234 001"
_QTY_LINE = "Количество: 2 шт"

# Колонки таблицы дополнения.
_COLUMNS = [120.0, 60.0, 60.0]


def _doc(path: Path) -> DocumentRecord:
    """Запись документа в описи с путём ``path``."""
    return DocumentRecord(path=str(path), sheet_title="Опросный лист")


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
    """Скан без текстового слоя читается через OCR, доверие понижается."""

    class FakeOcr:
        """OCR-заглушка: возвращает текст, нарисованный на странице."""

        def __init__(self) -> None:
            self.calls = 0

        def recognize(self, image: Image.Image) -> str:
            self.calls += 1
            return f"{_HEADING}\n{_QTY_LINE}"

    image = Image.new("RGB", (595, 842), "white")
    path = make_scan_pdf(tmp_path / "scan.pdf", image)
    ocr = FakeOcr()

    result = extract(_doc(path), path, ocr=ocr)

    assert ocr.calls == 1
    assert len(result.positions) == 1
    assert result.positions[0].name == "Шкафа ШЗ 1234 001"
    assert result.positions[0].quantity == 2.0
    assert result.positions[0].confidence == 0.7 * 0.8
    assert result.positions[0].sources[0].ocr is True
