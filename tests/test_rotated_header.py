"""Шапки с вертикальными подписями граф и название спецификации вдали от таблицы."""

from __future__ import annotations

from pathlib import Path

import pdfplumber
import pytest
from reportlab.lib.pagesizes import A3, landscape
from reportlab.pdfgen import canvas

from pdf_helpers import draw_table, make_pdf_cyr
from tender.ingest.pdf_features import analyze_pdf
from tender.pdf.clean import layout_from_pdf_page
from tender.pdf.spec_pages import find_spec_pages, is_spec_table
from tender.pdf.table import RawTable, detect_roles, find_tables

_WIDTHS = [40.0, 120.0, 200.0, 30.0, 40.0, 80.0]
_HEADER = ["Поз.", "Обозначение", "Наименование", "Кол.", "Масса\nед., кг", "Примечание"]
_ROWS = [["1", "ГОСТ 1-90", "Швеллер 20", "2", "18,4", ""], ["2", "ГОСТ 2-90", "Уголок 50", "4", "3,8", ""]]


def _file(
    path: Path,
    turned: dict[int, int],
    header: list[str] | None = None,
    side: str = "",
) -> Path:
    """PDF с таблицей, где графы ``turned`` подписаны вертикально (номер графы → угол)."""
    titles = header or _HEADER

    def draw(c: canvas.Canvas, font: str) -> None:
        flat = ["" if index in turned else title for index, title in enumerate(titles)]
        draw_table(c, font, 60, 700, _WIDTHS, [flat, *_ROWS], row_heights=[75, 16, 16])
        for index, angle in turned.items():
            for number, part in enumerate(titles[index].split("\n")):
                c.saveState()
                x = 60 + sum(_WIDTHS[:index]) + 12 + 11 * number
                if angle == 90:
                    c.translate(x, 629)
                else:
                    c.translate(60 + sum(_WIDTHS[: index + 1]) - 12 - 11 * number, 696)
                c.rotate(angle)
                c.drawString(0, 0, part)
                c.restoreState()
        if side:
            c.saveState()
            c.translate(50, 629)
            c.rotate(90)
            c.drawString(0, 0, side)
            c.restoreState()

    return make_pdf_cyr(path, [draw], landscape(A3))


def _tables(path: Path) -> list[RawTable]:
    """Таблицы первой страницы."""
    with pdfplumber.open(path) as pdf:
        return find_tables(layout_from_pdf_page(pdf.pages[0], 1))


@pytest.mark.parametrize("angle", [90, -90])
@pytest.mark.parametrize("turned", [[3], [3, 4], [0, 3, 4, 5]])
def test_vertical_columns_are_read(tmp_path: Path, turned: list[int], angle: int) -> None:
    """Узкие графы подписаны снизу вверх или сверху вниз: шапка та же, что у обычной таблицы."""
    path = _file(tmp_path / "a.pdf", dict.fromkeys(turned, angle))

    tables = _tables(path)

    assert [table.header for table in tables] == [[" ".join(title.split()) for title in _HEADER]]
    assert tables[0].rows == _ROWS
    assert analyze_pdf(path).table_pages == [1]
    assert find_spec_pages(path, [1]) == [1]


def test_vertical_hyphenation(tmp_path: Path) -> None:
    """Перенос слова в вертикальной подписи склеивается."""
    header = [*_HEADER[:3], "Коли-\nчество", *_HEADER[4:]]

    assert _tables(_file(tmp_path / "a.pdf", {3: 90}, header))[0].header[3] == "Количество"


def test_side_field_is_not_a_column(tmp_path: Path) -> None:
    """Боковое поле рамки листа рядом с таблицей в шапку не попадает."""
    table = _tables(_file(tmp_path / "a.pdf", {3: 90}, side="Взам. инв. №"))[0]

    assert table.header[0] == "Поз."
    assert not any("инв" in title.lower() for title in table.header)


def test_flat_header_is_unchanged_by_side_text(tmp_path: Path) -> None:
    """Обычная таблица читается одинаково с вертикальной надписью рядом и без неё."""
    plain = _tables(_file(tmp_path / "a.pdf", {}))
    noisy = _tables(_file(tmp_path / "b.pdf", {}, side="Ось 5"))

    assert plain == noisy


def test_landscape_sheet_stored_as_portrait(tmp_path: Path) -> None:
    """Лист записан боком и повёрнут при показе: вертикальным считается то, что видно вертикальным."""

    def draw(c: canvas.Canvas, font: str) -> None:
        c.setPageRotation(90)
        c.translate(842, 0)
        c.rotate(90)
        flat = [title if index != 3 else "" for index, title in enumerate(_HEADER)]
        draw_table(c, font, 60, 700, _WIDTHS, [flat, *_ROWS], row_heights=[75, 16, 16])
        c.translate(432, 629)
        c.rotate(90)
        c.drawString(0, 0, "Кол.")

    tables = _tables(make_pdf_cyr(tmp_path / "a.pdf", [draw], (842, 1191)))

    assert [table.header[3] for table in tables] == ["Кол."]
    assert tables[0].rows == _ROWS


def _raw(caption: str, header: list[str], sheet_title: str = "") -> RawTable:
    """Таблица без файла с одной строкой данных."""
    row = ["1", "Балка", "2", "5"][: len(header)]
    return RawTable(
        page=1, header=header, roles=detect_roles(header), caption=caption, rows=[row], sheet_title=sheet_title
    )


_FORM = ["Поз.", "Наименование", "Кол.", "Масса, кг"]
_SHORT = ["Поз.", "Наименование", "Кол."]


@pytest.mark.parametrize(
    ("caption", "sheet_title", "header", "expected"),
    [
        ("Спецификация элементов машинного зала", "", _FORM, True),
        ("Спецификация к опорам транспортной галереи", "", _FORM, True),
        ("План. Экспликация помещений. Спецификация элементов", "", _FORM, True),
        ("Спецификация элементов", "План и экспликация помещений", _FORM, True),
        ("Ведомость материалов", "Транспортная схема", _FORM, True),
        ("", "Экспликация помещений", _FORM, False),
        ("Экспликация помещений", "Спецификация элементов", _FORM, False),
        ("Потребность в машинах", "", _FORM, False),
        ("Схемы строповки элементов", "", _FORM, False),
        ("Комплект оснастки", "", _FORM, False),
        ("", "", ["Поз.", "Наименование груза", "Кол.", "Масса, кг"], False),
        ("Спецификация", "", _SHORT, True),
        ("Состав узла", "", _SHORT, False),
        ("", "Спецификация", _SHORT, False),
    ],
)
def test_caption_and_sheet_title(caption: str, sheet_title: str, header: list[str], expected: bool) -> None:
    """Своя подпись таблицы важнее названия листа, а слово «спецификация» — посторонних слов."""
    assert is_spec_table(_raw(caption, header, sheet_title)) is expected


@pytest.mark.parametrize(
    ("gap", "title", "expected"),
    [
        (20, "Спецификация элементов", "Спецификация элементов"),
        (100, "Спецификация элементов", "Спецификация элементов"),
        (100, "Ведомость материалов", "Ведомость материалов"),
        (100, "Разрез 1-1", ""),
        (200, "Спецификация элементов", ""),
    ],
)
def test_far_caption(tmp_path: Path, gap: int, title: str, expected: str) -> None:
    """На расстоянии к таблице относится только название перечня."""

    def draw(c: canvas.Canvas, font: str) -> None:
        c.setFont(font, 10)
        c.drawString(70, 600 + gap, title)
        draw_table(c, font, 60, 600, _WIDTHS, [_HEADER, *_ROWS], row_heights=[32, 16, 16])

    path = make_pdf_cyr(tmp_path / "a.pdf", [draw], landscape(A3))

    assert _tables(path)[0].caption == expected
