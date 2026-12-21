"""Тесты разметки страниц PDF: слова, линии, штамп и починка кракозябры.

Файлы создаются в ``tmp_path`` через :mod:`pdf_helpers`; реальные данные не нужны.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pdfplumber
from PIL import Image
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen import canvas

from pdf_helpers import draw_table, make_pdf_cyr, make_scan_pdf, register_cyr_font
from tender.pdf.clean import layout_from_pdf_page, layout_from_words, merge_rules, page_needs_ocr
from tender.pdf.layout import Rule, Word

# Кракозябра: байты cp1251 слова «Лоток», прочитанные как latin-1.
_MOJIBAKE = "Ëîòîê"
_MOJIBAKE_FIXED = "Лоток"

# Заголовки ячеек штампа и содержимое листа.
_STAMP_HEADERS = ["Изм.", "Кол.уч.", "Лист", "№ док.", "Подп.", "Дата"]


def _draw_twice(c: canvas.Canvas, font: str) -> None:
    """Одна и та же строка, напечатанная дважды со сдвигом в 0.2 pt."""
    c.setFont(font, 12)
    c.drawString(50, 700, "Кабель силовой")
    c.drawString(50.2, 700, "Кабель силовой")


def _draw_rotated(c: canvas.Canvas, font: str) -> None:
    """Строка, повёрнутая на 90 градусов: боковое поле штампа."""
    c.setFont(font, 12)
    c.saveState()
    c.translate(60, 400)
    c.rotate(90)
    c.drawString(0, 0, "Щит учета")
    c.restoreState()


def _draw_mojibake(c: canvas.Canvas, font: str) -> None:
    """Строка-кракозябра шрифтом Helvetica (латиница с диакритикой)."""
    c.setFont("Helvetica", 12)
    c.drawString(50, 700, _MOJIBAKE)


def _draw_sheet(c: canvas.Canvas, font: str) -> None:
    """Лист со штампом: заголовок, название листа и шифр в основной надписи."""
    c.setFont(font, 12)
    c.drawString(50, 700, "Щит учета электрической энергии")
    c.setFont(font, 9)
    for index, text in enumerate(_STAMP_HEADERS):
        c.drawString(300 + index * 40, 120, text)
    # Название листа и шифр — в области штампа, ниже строки заголовков.
    c.setFont(font, 14)
    c.drawString(300, 95, "Щит учета электрической энергии")
    c.setFont(font, 9)
    c.drawString(560, 95, "АБ-12-ЭМ.1")


def test_duplicate_line_appears_once(tmp_path: Path) -> None:
    """Строка, напечатанная дважды со сдвигом 0.2 pt, встречается один раз."""
    register_cyr_font()
    path = make_pdf_cyr(tmp_path / "twice.pdf", [_draw_twice])

    with pdfplumber.open(path) as pdf:
        layout = layout_from_pdf_page(pdf.pages[0], 1, needs_encoding_fix=False)

    text = " ".join(word.text for word in layout.words)
    assert text.count("Кабель") == 1
    assert text.count("силовой") == 1


def test_rotated_text_is_absent(tmp_path: Path) -> None:
    """Повёрнутый на 90 градусов текст не попадает в слова страницы."""
    register_cyr_font()
    path = make_pdf_cyr(tmp_path / "rotated.pdf", [_draw_rotated])

    with pdfplumber.open(path) as pdf:
        layout = layout_from_pdf_page(pdf.pages[0], 1, needs_encoding_fix=False)

    assert "Щит" not in [word.text for word in layout.words]
    assert layout.words == []


def test_mojibake_fixed_always(tmp_path: Path) -> None:
    """Кракозябра чинится независимо от ``needs_encoding_fix``."""
    path = make_pdf_cyr(tmp_path / "mojibake.pdf", [_draw_mojibake])

    with pdfplumber.open(path) as pdf:
        page = pdf.pages[0]
        assert [word.text for word in layout_from_pdf_page(page, 1, False).words] == [
            _MOJIBAKE_FIXED
        ]
        assert [word.text for word in layout_from_pdf_page(page, 1, True).words] == [
            _MOJIBAKE_FIXED
        ]


def test_normal_text_unchanged(tmp_path: Path) -> None:
    """Обычный кириллический и английский текст починкой не меняется."""
    cyrillic = ["Кабель", "силовой", "ВВГнг"]
    english = ["Cable", "power", "supply"]

    def draw(words: list[str]) -> Callable[[canvas.Canvas, str], None]:
        def page(c: canvas.Canvas, font: str) -> None:
            c.setFont(font, 12)
            c.drawString(50, 700, " ".join(words))

        return page

    cases = (
        (tmp_path / "cyr.pdf", cyrillic),
        (tmp_path / "eng.pdf", english),
    )
    for path, expected in cases:
        make_pdf_cyr(path, [draw(expected)])
        with pdfplumber.open(path) as pdf:
            page = pdf.pages[0]
            for flag in (False, True):
                layout = layout_from_pdf_page(page, 1, flag)
                assert [word.text for word in layout.words] == expected


def test_overlapping_glyphs_split_into_words(tmp_path: Path) -> None:
    """Слова, нарисованные посимвольно со сдвигом, не склеиваются в одно."""
    font = register_cyr_font()

    def draw(c: canvas.Canvas, font: str) -> None:
        c.setFont(font, 12)
        x = 50.0
        for char in "Шкаф":
            c.drawString(x, 700, char)
            x += pdfmetrics.stringWidth(char, font, 12)
        # Пробел рисуется как отдельный символ в конце первого слова.
        c.drawString(x, 700, " ")
        # Второе слово начинается на пункт левее начала пробела: глифы наезжают друг
        # на друга, и без ``use_text_flow`` pdfplumber склеил бы слова в одно.
        x -= 1.0
        for char in "зажимов":
            c.drawString(x, 700, char)
            x += pdfmetrics.stringWidth(char, font, 12)

    path = make_pdf_cyr(tmp_path / "overlap.pdf", [draw])

    with pdfplumber.open(path) as pdf:
        layout = layout_from_pdf_page(pdf.pages[0], 1, needs_encoding_fix=False)

    assert [word.text for word in layout.words] == ["Шкаф", "зажимов"]


def test_stamp_cut_off_and_sheet_fields(tmp_path: Path) -> None:
    """Штамп отсекается, шифр и название листа находятся."""
    register_cyr_font()
    path = make_pdf_cyr(tmp_path / "sheet.pdf", [_draw_sheet])

    with pdfplumber.open(path) as pdf:
        layout = layout_from_pdf_page(pdf.pages[0], 1, needs_encoding_fix=False)

    assert layout.stamp_top is not None
    assert layout.sheet_code == "АБ-12-ЭМ.1"
    assert layout.sheet_title == "Щит учета электрической энергии"
    assert "Изм." not in [word.text for word in layout.words]
    assert "Изм." in [word.text for word in layout.stamp_words]


def test_rules_are_merged(tmp_path: Path) -> None:
    """Горизонтальные отрезки таблицы склеены в длинные линии."""
    register_cyr_font()

    def draw(c: canvas.Canvas, font: str) -> None:
        draw_table(c, font, 50, 700, [80, 80], [["№", "Наименование"], ["1", "Кабель"]])

    path = make_pdf_cyr(tmp_path / "table.pdf", [draw])

    with pdfplumber.open(path) as pdf:
        layout = layout_from_pdf_page(pdf.pages[0], 1, needs_encoding_fix=False)

    assert len(layout.h_rules) == 3
    assert all(rule.x1 - rule.x0 > 100 for rule in layout.h_rules)


def test_merge_rules_joins_close_segments() -> None:
    """Отрезки с разрывом не больше трёх пунктов склеиваются."""
    close = [
        Rule(x0=0.0, x1=50.0, top=100.0, bottom=100.0),
        Rule(x0=52.0, x1=100.0, top=100.0, bottom=100.0),
    ]
    far = [
        Rule(x0=0.0, x1=50.0, top=100.0, bottom=100.0),
        Rule(x0=60.0, x1=100.0, top=100.0, bottom=100.0),
    ]

    assert len(merge_rules(close, horizontal=True)) == 1
    assert merge_rules(close, horizontal=True)[0].x1 == 100.0
    assert len(merge_rules(far, horizontal=True)) == 2


def test_merge_rules_vertical() -> None:
    """Вертикальные отрезки склеиваются по ``x`` и разрыву по ``y``."""
    close = [
        Rule(x0=50.0, x1=50.0, top=0.0, bottom=100.0),
        Rule(x0=50.0, x1=50.0, top=102.0, bottom=200.0),
    ]

    merged = merge_rules(close, horizontal=False)

    assert len(merged) == 1
    assert merged[0].top == 0.0
    assert merged[0].bottom == 200.0


def test_merge_rules_chains_three_horizontal() -> None:
    """Цепочка из трёх горизонтальных отрезков склеивается независимо от порядка."""
    segments = [
        Rule(x0=0.0, x1=50.0, top=100.0, bottom=100.0),
        Rule(x0=52.0, x1=100.0, top=100.0, bottom=100.0),
        Rule(x0=102.0, x1=150.0, top=100.0, bottom=100.0),
    ]

    expected = [Rule(x0=0.0, x1=150.0, top=100.0, bottom=100.0)]
    for order in (segments, list(reversed(segments)), [segments[2], segments[0], segments[1]]):
        assert merge_rules(order, horizontal=True) == expected


def test_merge_rules_chains_three_vertical() -> None:
    """Цепочка из трёх вертикальных отрезков склеивается независимо от порядка."""
    segments = [
        Rule(x0=50.0, x1=50.0, top=0.0, bottom=100.0),
        Rule(x0=50.0, x1=50.0, top=102.0, bottom=200.0),
        Rule(x0=50.0, x1=50.0, top=202.0, bottom=300.0),
    ]

    expected = [Rule(x0=50.0, x1=50.0, top=0.0, bottom=300.0)]
    for order in (segments, list(reversed(segments)), [segments[2], segments[0], segments[1]]):
        assert merge_rules(order, horizontal=False) == expected


def test_merge_rules_empty() -> None:
    """Пустой список отрезков остаётся пустым."""
    assert merge_rules([], horizontal=True) == []


def test_layout_from_words_sets_ocr(tmp_path: Path) -> None:
    """Разметка из слов распознавания помечена как OCR и без линий."""
    words = [
        Word(text="Кабель", x0=50.0, x1=90.0, top=100.0, bottom=110.0),
        Word(text="силовой", x0=95.0, x1=140.0, top=100.0, bottom=110.0),
    ]

    layout = layout_from_words(words, 3, 595.0, 842.0)

    assert layout.ocr is True
    assert layout.number == 3
    assert layout.width == 595.0
    assert layout.height == 842.0
    assert layout.h_rules == []
    assert layout.v_rules == []
    assert layout.words == words


def test_raster_image_page_needs_ocr(tmp_path: Path) -> None:
    """Картинка на 60 % листа и три слова в углу: содержимого в текстовом слое нет."""
    register_cyr_font()
    image_path = tmp_path / "pic.png"
    Image.new("RGB", (60, 40), "gray").save(image_path)

    def draw(c: canvas.Canvas, font: str) -> None:
        # A4: 595 × 842 pt; картинка занимает 555 × 540 pt ≈ 60 % площади.
        c.drawImage(str(image_path), 20, 100, width=555, height=540)
        c.setFont(font, 12)
        c.drawString(50, 780, "Лист")
        c.drawString(50, 760, "1")
        c.drawString(50, 740, "из1")

    path = make_pdf_cyr(tmp_path / "pic.pdf", [draw])

    with pdfplumber.open(path) as pdf:
        page = pdf.pages[0]
        layout = layout_from_pdf_page(page, 1, needs_encoding_fix=False)

    assert page_needs_ocr(page, layout) is True


def test_vector_drawing_page_needs_ocr(tmp_path: Path) -> None:
    """Страница из сотен коротких отрезков с десятью словами читается через OCR."""
    register_cyr_font()

    def draw(c: canvas.Canvas, font: str) -> None:
        # 400 отрезков сетки: векторных объектов больше порога.
        c.setLineWidth(0.3)
        for index in range(400):
            x = 50 + (index % 20) * 25
            y = 100 + (index // 20) * 30
            c.line(x, y, x + 20, y)
        c.setFont(font, 12)
        for index in range(10):
            c.drawString(50, 700 + index * 12, f"Слово{index}")

    path = make_pdf_cyr(tmp_path / "vectors.pdf", [draw])

    with pdfplumber.open(path) as pdf:
        page = pdf.pages[0]
        layout = layout_from_pdf_page(page, 1, needs_encoding_fix=False)

    assert page_needs_ocr(page, layout) is True


def test_text_page_does_not_need_ocr(tmp_path: Path) -> None:
    """Шестьдесят слов обычного текста без картинок и линий OCR не требуют."""
    register_cyr_font()

    def draw(c: canvas.Canvas, font: str) -> None:
        c.setFont(font, 12)
        for index in range(60):
            c.drawString(50, 800 - index * 12, f"Позиция номер {index}")

    path = make_pdf_cyr(tmp_path / "text.pdf", [draw])

    with pdfplumber.open(path) as pdf:
        page = pdf.pages[0]
        layout = layout_from_pdf_page(page, 1, needs_encoding_fix=False)

    assert page_needs_ocr(page, layout) is False


def test_few_words_without_drawings_does_not_need_ocr(tmp_path: Path) -> None:
    """Тридцать слов и ничего больше: порог картинок и линий не достигнут."""
    register_cyr_font()

    def draw(c: canvas.Canvas, font: str) -> None:
        c.setFont(font, 12)
        for index in range(30):
            # Одно слово в строке: тридцать слов, а не шестьдесят.
            c.drawString(50, 800 - index * 20, f"Слово{index}")

    path = make_pdf_cyr(tmp_path / "few.pdf", [draw])

    with pdfplumber.open(path) as pdf:
        page = pdf.pages[0]
        layout = layout_from_pdf_page(page, 1, needs_encoding_fix=False)

    assert page_needs_ocr(page, layout) is False


def test_empty_page_does_not_need_ocr(tmp_path: Path) -> None:
    """Пустая страница без слов, картинок и линий OCR не требует."""
    # Лист рисуется напрямую: ``make_pdf_cyr`` без отрисовщиков страниц не создаёт.
    path = tmp_path / "empty.pdf"
    c = canvas.Canvas(str(path))
    c.showPage()
    c.save()

    with pdfplumber.open(path) as pdf:
        page = pdf.pages[0]
        layout = layout_from_pdf_page(page, 1, needs_encoding_fix=False)

    assert page_needs_ocr(page, layout) is False


def test_scan_pdf_has_no_text(tmp_path: Path) -> None:
    """Скан без текстового слоя даёт пустой список слов."""
    image = Image.new("RGB", (200, 100), "white")
    path = make_scan_pdf(tmp_path / "scan.pdf", image)

    with pdfplumber.open(path) as pdf:
        layout = layout_from_pdf_page(pdf.pages[0], 1, needs_encoding_fix=False)

    assert layout.words == []
    assert layout.ocr is False
