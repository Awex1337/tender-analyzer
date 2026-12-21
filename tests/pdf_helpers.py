"""Общие помощники тестов PDF: шрифт с кириллицей, таблицы и сканы.

Импортируется как ``from pdf_helpers import ...``: каталог ``tests`` попадает в
``sys.path`` через ``pythonpath`` в ``pyproject.toml``.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Callable

import pytest
from PIL import Image
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

__all__ = ["draw_table", "make_pdf_cyr", "make_scan_pdf", "register_cyr_font"]

#: Пути к TTF-шрифта с кириллицей; проверяются по порядку.
_FONT_PATHS: tuple[str, ...] = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/TTF/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
)

#: Имя регистрируемого шрифта в reportlab.
_FONT_NAME = "CyrFont"

#: Отступ первой строки сверху и межстрочный шаг, в пунктах.
_TOP_MARGIN = 40
_LINE_STEP = 14


def register_cyr_font() -> str:
    """Зарегистрировать TTF-шрифт с кириллицей и вернуть его имя.

    Returns:
        Имя шрифта, которым можно рисовать в reportlab.

    Raises:
        pytest.skip.Exception: если ни один из известных TTF-шрифтов не найден.
    """
    for path in _FONT_PATHS:
        if Path(path).is_file():
            pdfmetrics.registerFont(TTFont(_FONT_NAME, path))
            return _FONT_NAME
    pytest.skip("нет TTF-шрифта с кириллицей")


def make_pdf_cyr(
    path: Path,
    pages: list[Callable[[canvas.Canvas, str], None]],
    pagesize: tuple[float, float] = A4,
) -> Path:
    """Создать PDF-файл ``path`` из ``pages`` и вернуть путь к нему.

    Каждый элемент ``pages`` — функция ``draw(c, font)``, рисующая свою страницу;
    в reportlab ось ``y`` идёт снизу вверх.

    Args:
        path: Путь к создаваемому файлу.
        pages: Функции отрисовки страниц.
        pagesize: Размер страницы в пунктах.

    Returns:
        Путь к созданному файлу.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)

    font = register_cyr_font()
    pdf = canvas.Canvas(str(target), pagesize=pagesize)
    for draw in pages:
        draw(pdf, font)
        pdf.showPage()
    pdf.save()
    return target


def draw_table(
    c: canvas.Canvas,
    font: str,
    x: float,
    y_top: float,
    col_widths: list[float],
    rows: list[list[str]],
    row_height: float = 14.0,
    font_size: float = 9.0,
    lines: bool = True,
    row_heights: list[float] | None = None,
) -> float:
    """Нарисовать таблицу и вернуть ``y`` её нижней границы.

    Ячейка может содержать ``'\\n'``: тогда в ней рисуется несколько строк, а высота
    строки растёт по числу строк в ней.

    Args:
        c: Холст страницы.
        font: Имя шрифта.
        x: Левая граница таблицы.
        y_top: Верхняя граница таблицы (в системе координат reportlab).
        col_widths: Ширины колонок.
        rows: Строки таблицы: список ячеек-строк.
        row_height: Базовая высота строки.
        font_size: Размер шрифта.
        lines: Рисовать ли рамку и разделители.
        row_heights: Готовые высоты строк; по умолчанию считаются по числу строк
            в ячейках (``row_height * (число строк ячейки)``).

    Returns:
        ``y`` нижней границы таблицы.
    """
    c.setFont(font, font_size)
    if row_heights is None:
        # Высота каждой строки — максимум по её ячейкам.
        row_heights = [
            row_height * max(cell.count("\n") + 1 for cell in row) if row else row_height
            for row in rows
        ]

    y = y_top
    for row, height in zip(rows, row_heights, strict=True):
        cell_x = x
        for width, cell in zip(col_widths, row, strict=True):
            if lines:
                c.rect(cell_x, y - height, width, height)
            for offset, part in enumerate(cell.split("\n")):
                c.drawString(cell_x + 2, y - 10 - offset * _LINE_STEP, part)
            cell_x += width
        y -= height
    return y


def make_scan_pdf(path: Path, image: Image.Image) -> Path:
    """Положить изображение Pillow в одностраничный PDF и вернуть путь к нему.

    Args:
        path: Путь к создаваемому файлу.
        image: Изображение, которое нужно вставить на страницу.

    Returns:
        Путь к созданному файлу.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)

    width, height = image.size
    pdf = canvas.Canvas(str(target), pagesize=(width, height))
    # ``drawImage`` принимает только путь к файлу, поэтому картинка сохраняется во временный файл.
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "scan.png"
        image.save(source)
        pdf.drawImage(str(source), 0, 0, width=width, height=height)
    pdf.showPage()
    pdf.save()
    return target
