"""Экран «Документы»: просмотр PDF и скачивание файлов через браузер."""

from __future__ import annotations

from datetime import datetime
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image
from reportlab.pdfgen import canvas
from streamlit.testing.v1 import AppTest

import tender.ui
from tender.config import work_dir
from tender.ingest.inventory import DocumentRecord, Inventory, save_inventory
from tender.preview import pdf_page_count, pdf_sheet
from tender.ui import file_view

SLUG = "t"


def make_pdf(path: Path, pages: int, size: tuple[float, float] = (595, 842)) -> Path:
    """PDF из ``pages`` страниц размера ``size``."""
    pdf = canvas.Canvas(str(path), pagesize=size)
    for number in range(1, pages + 1):
        pdf.drawString(72, 72, f"Page {number}")
        pdf.showPage()
    pdf.save()
    return path


@pytest.fixture
def files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Рабочая папка файлов тендера: PDF, испорченный PDF и нечитаемый чертёж."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    raw = tmp_path / "tenders" / SLUG / "raw"
    raw.mkdir(parents=True)
    folder = work_dir(SLUG) / "files"
    folder.mkdir(parents=True)
    make_pdf(folder / "а.pdf", 3)
    (folder / "б.pdf").write_bytes(b"broken")
    (folder / "в.dwg").write_bytes(b"drawing")
    names = ("а.pdf", "б.pdf", "в.dwg", "нет.docx")
    for name in names:
        (raw / name).write_bytes(b"1")
    save_inventory(
        Inventory(
            tender=SLUG,
            created_at=datetime.now(),
            documents=[
                DocumentRecord(path=name, ext=Path(name).suffix, size=1, sha256=name)
                for name in names
            ],
        ),
        work_dir(SLUG) / "inventory.json",
    )
    return folder


def open_documents() -> AppTest:
    """Приложение на экране «Документы»."""
    at = AppTest.from_file(
        Path(tender.ui.__file__).with_name("app.py"), default_timeout=30
    ).run()
    at.button(key="screen-Документы").click().run()
    assert not at.exception
    return at


def openers(at: AppTest) -> list:
    """Кнопки «Открыть» и «Нет файла» по порядку файлов."""
    # В блоке «Проверьте файлы» те же кнопки стоят ещё раз.
    keys = [(item, item.key or "") for item in at.button]
    return [
        item for item, key in keys
        if key.startswith("link-file-") and not key.startswith("link-file-doubt-")
    ]


def downloads(at: AppTest) -> list:
    """Кнопки «Скачать» по порядку."""
    return [item for item in at.get("download_button") if item.proto.label == "Скачать"]


def test_each_file_has_its_button(files: Path) -> None:
    """PDF открывается, другой формат скачивается, пропавший файл назван прямо."""
    at = open_documents()
    assert [(item.label, item.disabled) for item in openers(at)] == [
        ("Открыть", False),
        ("Открыть", False),
        ("Нет файла", True),
    ]
    assert len(downloads(at)) == 1


def test_pdf_pages_turn(files: Path) -> None:
    """В окне просмотра страницы листаются, за край уйти нельзя."""
    at = open_documents()
    openers(at)[0].click().run()
    assert not at.exception and not at.warning
    assert at.number_input(key="file-page").value == 1
    assert at.button(key="file-prev").disabled
    at.button(key="file-next").click().run()
    assert at.number_input(key="file-page").value == 2
    at.number_input(key="file-page").set_value(3).run()
    assert not at.exception
    assert at.button(key="file-next").disabled
    # Ещё одна кнопка скачивания в самом окне.
    assert len(downloads(at)) == 2


def test_broken_pdf_can_be_downloaded(files: Path) -> None:
    """Испорченный PDF не роняет экран, его можно скачать."""
    at = open_documents()
    openers(at)[1].click().run()
    assert not at.exception
    assert "скачайте" in at.warning[0].value
    assert len(downloads(at)) == 2


def test_viewing_changes_nothing(files: Path) -> None:
    """Просмотр не меняет рабочую папку тендера: перечень не устареет."""
    work = work_dir(SLUG)
    before = {p: p.read_bytes() for p in work.rglob("*") if p.is_file()}
    openers(open_documents())[0].click().run()
    assert {p: p.read_bytes() for p in work.rglob("*") if p.is_file()} == before


def test_download_gives_the_file_itself(
    files: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Скачивается сам файл под своим именем, до нажатия он не читается."""
    calls = []
    monkeypatch.setattr(
        file_view.st, "download_button", lambda label, data, **kw: calls.append((data, kw))
    )
    file_view.file_button(SLUG, "в.dwg", "1")
    [(data, options)] = calls
    assert data() == b"drawing"
    assert options["file_name"] == "в.dwg"


def test_sheet_has_same_width_for_any_format(tmp_path: Path) -> None:
    """Большой чертёж не раздувает картинку."""
    big = make_pdf(tmp_path / "big.pdf", 2, (2384, 1684))
    assert pdf_page_count(big) == 2
    image = Image.open(BytesIO(pdf_sheet(big, 2, 1200)))
    assert image.format == "JPEG"
    assert abs(image.width - 1200) <= 1
