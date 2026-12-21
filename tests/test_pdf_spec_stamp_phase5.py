"""Шифр и штамп текстового слоя в разметке страницы, распознанной OCR."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tender.extract.pdf_spec import _ocr_page_data
from tender.pdf.layout import PageLayout, Rule, Word


class _FakeOcrPage:
    """Ответ распознавания: слова, текст и найденные линии разметки."""

    def __init__(
        self,
        words: list[Word],
        text: str = "",
        h_rules: list[Rule] | None = None,
        v_rules: list[Rule] | None = None,
    ) -> None:
        self.words = words
        self.text = text
        self.h_rules: list[Rule] = list(h_rules or [])
        self.v_rules: list[Rule] = list(v_rules or [])


def _text_layout(sheet_code: str | None, sheet_title: str | None) -> PageLayout:
    """Разметка текстового слоя с шифром и названием листа."""
    return PageLayout(
        number=1,
        width=595.0,
        height=842.0,
        words=[],
        sheet_code=sheet_code,
        sheet_title=sheet_title,
    )


def _ocr_words() -> list[Word]:
    """Слова распознавания без штампа: только наименование позиции."""
    return [
        Word(text="Кабель", x0=50.0, x1=100.0, top=100.0, bottom=112.0),
        Word(text="ВВГнг", x0=110.0, x1=160.0, top=100.0, bottom=112.0),
    ]


def test_ocr_page_data_keeps_text_layer_sheet_code(tmp_path: Path) -> None:
    """Шифр и название листа текстового слоя сохраняются, когда OCR их не дал."""
    layout = _ocr_page_data(
        tmp_path / "spec.pdf",
        1,
        _FakeOcrPage(_ocr_words()),
        _text_layout("АБ-12-ЭМ.1-ОЛ1", "Спецификация оборудования"),
    )

    assert layout is not None
    assert layout.layout is not None
    assert layout.layout.sheet_code == "АБ-12-ЭМ.1-ОЛ1"
    assert layout.layout.sheet_title == "Спецификация оборудования"
    assert layout.ocr is True


def test_ocr_page_data_keeps_ocr_sheet_code(tmp_path: Path) -> None:
    """Шифр, выданный распознаванием, не перезаписывается текстовым слоем."""
    words = _ocr_words() + [
        Word(text="Лист", x0=400.0, x1=440.0, top=700.0, bottom=712.0),
        Word(text="АБ-12-ЭМ.2-ОЛ1", x0=450.0, x1=570.0, top=700.0, bottom=712.0),
    ]
    # Линии штампа: без них слова штампа не попадут в ``stamp_words``.
    page = _FakeOcrPage(
        words,
        h_rules=[
            Rule(top=690.0, x0=390.0, x1=580.0),
            Rule(top=720.0, x0=390.0, x1=580.0),
        ],
        v_rules=[
            Rule(x0=390.0, top=690.0, bottom=720.0),
            Rule(x0=580.0, top=690.0, bottom=720.0),
        ],
    )

    layout = _ocr_page_data(
        tmp_path / "spec.pdf",
        1,
        page,
        _text_layout("АБ-12-ЭМ.1-ОЛ1", "Спецификация оборудования"),
    )

    assert layout is not None
    assert layout.layout is not None
    assert layout.layout.sheet_code == "АБ-12-ЭМ.2-ОЛ1"
    assert layout.ocr is True
