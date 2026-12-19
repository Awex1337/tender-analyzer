"""Помощники тестов приёма пакета тендера.

Импортируется как ``from ingest_helpers import make_pdf``: каталог ``tests``
попадает в ``sys.path`` через ``pythonpath`` в ``pyproject.toml``.
"""

from __future__ import annotations

from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

__all__ = ["make_pdf"]

# Ширина куска текста на строку и вертикальный шаг между строками, в пунктах.
_CHUNK = 70
_LINE_STEP = 14

# Отступ первой строки сверху и межстрочный шаг, в пунктах.
_TOP_MARGIN = 40


def make_pdf(path: Path, pages: list[str | None]) -> Path:
    """Создать PDF-файл ``path`` из ``pages`` и вернуть путь к нему.

    Строка печатается шрифтом Helvetica 10, разбитым на куски по 70 символов;
    элемент ``None`` даёт страницу только с закрашенным прямоугольником, то есть
    «скан» без текстового слоя.

    Шрифт Helvetica не содержит кириллицы, поэтому текст страниц должен быть
    в пределах Latin-1.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)

    pdf = canvas.Canvas(str(target), pagesize=A4)
    for text in pages:
        if text is None:
            pdf.rect(100, 100, 300, 300, fill=1)
        else:
            pdf.setFont("Helvetica", 10)
            y = A4[1] - _TOP_MARGIN
            for start in range(0, len(text), _CHUNK):
                pdf.drawString(50, y, text[start : start + _CHUNK])
                y -= _LINE_STEP
        pdf.showPage()
    pdf.save()
    return target
