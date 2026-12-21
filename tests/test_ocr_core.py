"""Ядро OCR: рендер страницы, кэш на диске, выбор движка."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from PIL import Image
from reportlab.pdfgen import canvas

from tender.config import OcrSettings
from tender.pdf import ocr as ocr_module
from tender.pdf.layout import Word
from tender.pdf.ocr import CachedOcr, OcrPage, make_ocr, render_page


def _pdf(path: Path, size: tuple[float, float] = (200.0, 100.0)) -> Path:
    c = canvas.Canvas(str(path), pagesize=size)
    c.drawString(10, 50, "Test")
    c.showPage()
    c.save()
    return path


class CountingEngine:
    """Движок-заглушка: считает вызовы и запоминает масштаб."""

    name = "fake"

    def __init__(self) -> None:
        self.calls = 0
        self.scales: list[float] = []

    def recognize(self, image: Image.Image, scale: float = 1.0) -> OcrPage:
        self.calls += 1
        self.scales.append(scale)
        word = Word(text="Слово", x0=1.0, x1=20.0, top=2.0, bottom=10.0, size=8.0)
        return OcrPage(words=[word], text="Слово", engine=self.name)


def test_render_page_scale(tmp_path: Path) -> None:
    image, scale = render_page(_pdf(tmp_path / "a.pdf"), 1, 144)

    assert scale == pytest.approx(2.0)
    assert image.size == (400, 200)


def test_render_page_pixel_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ocr_module, "MAX_PIXELS", 20_000)

    image, scale = render_page(_pdf(tmp_path / "a.pdf"), 1, 300)

    assert image.size[0] * image.size[1] <= 20_000 * 1.05
    assert scale < 300 / 72


def test_cache_second_call_skips_engine(tmp_path: Path) -> None:
    engine = CountingEngine()
    cached = CachedOcr(engine, tmp_path / "cache", OcrSettings(dpi=72))
    path = _pdf(tmp_path / "a.pdf")

    first = cached.page(path, "abc", 1)
    second = cached.page(path, "abc", 1)

    assert engine.calls == 1
    assert engine.scales == [pytest.approx(1.0)]
    assert second == first
    assert second.words[0].text == "Слово"
    assert cached.cache_path("abc", 1).name.startswith("abc-p1-fake-")


def test_cache_depends_on_settings(tmp_path: Path) -> None:
    engine = CountingEngine()
    settings = OcrSettings(dpi=72)
    one = CachedOcr(engine, tmp_path, settings)
    two = CachedOcr(engine, tmp_path, dataclasses.replace(settings, psm=3))

    assert one.cache_path("abc", 1) != two.cache_path("abc", 1)


def test_corrupt_cache_is_ignored(tmp_path: Path) -> None:
    engine = CountingEngine()
    cached = CachedOcr(engine, tmp_path, OcrSettings(dpi=72))
    cached.cache_path("abc", 1).write_text("{не json", encoding="utf-8")

    page = cached.page(_pdf(tmp_path / "a.pdf"), "abc", 1)

    assert engine.calls == 1
    assert page.text == "Слово"
    assert OcrPage.model_validate_json(cached.cache_path("abc", 1).read_text(encoding="utf-8"))


def test_make_ocr_none() -> None:
    assert make_ocr(OcrSettings(engine="none")) is None


def test_make_ocr_uses_cache_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))

    engine = make_ocr(OcrSettings(engine="vlm", model="ocr-model"))

    assert isinstance(engine, CachedOcr)
    assert engine.cache_dir == tmp_path / "cache" / "ocr"
