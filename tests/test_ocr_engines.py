"""Тесты OCR-движков без установленного Tesseract и без сети."""

from __future__ import annotations

import base64
import io
import sys
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from PIL import Image

from tender.config import OcrSettings
from tender.pdf.ocr import (
    CachedOcr,
    OcrUnavailable,
    TesseractOcr,
    VlmOcr,
    make_ocr,
)


def _settings(**overrides: Any) -> OcrSettings:
    values: dict[str, Any] = {
        "engine": "tesseract",
        "lang": "rus+eng",
        "psm": 6,
        "timeout": 12.0,
        "min_conf": 40.0,
        "model": "",
        "base": "http://localhost:1234/v1",
        "max_px": 1280,
    }
    values.update(overrides)
    return OcrSettings(**values)


def _image(width: int = 100, height: int = 50) -> Image.Image:
    return Image.new("RGB", (width, height), "white")


def _fake_pytesseract(data: dict[str, list[Any]]) -> SimpleNamespace:
    return SimpleNamespace(
        image_to_data=lambda *args: data,
        Output=SimpleNamespace(DICT="dict"),
    )


def test_tesseract_divides_coordinates_by_scale(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/tesseract")
    data = {
        "text": ["Кабель"],
        "conf": ["80"],
        "left": ["100"],
        "top": ["200"],
        "width": ["50"],
        "height": ["20"],
    }
    monkeypatch.setitem(sys.modules, "pytesseract", _fake_pytesseract(data))

    page = TesseractOcr(_settings()).recognize(_image(), scale=2.0)

    assert len(page.words) == 1
    word = page.words[0]
    assert word.text == "Кабель"
    assert word.x0 == 50.0
    assert word.x1 == 75.0
    assert word.top == 100.0
    assert word.bottom == 110.0
    assert word.size == 10.0


def test_tesseract_filters_low_confidence_and_missing_confidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/tesseract")
    data = {
        "text": ["ниже", "нет", "ок"],
        "conf": ["10", "-1", "90"],
        "left": ["0", "0", "0"],
        "top": ["0", "0", "0"],
        "width": ["10", "10", "10"],
        "height": ["10", "10", "10"],
    }
    monkeypatch.setitem(sys.modules, "pytesseract", _fake_pytesseract(data))

    page = TesseractOcr(_settings(min_conf=40.0)).recognize(_image(), scale=1.0)

    assert [word.text for word in page.words] == ["ок"]


def test_tesseract_filters_table_noise_and_empty_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/tesseract")
    data = {
        "text": ["", "|", "—", "А"],
        "conf": ["90", "90", "90", "90"],
        "left": ["0", "0", "0", "0"],
        "top": ["0", "0", "0", "0"],
        "width": ["1", "1", "1", "1"],
        "height": ["1", "1", "1", "1"],
    }
    monkeypatch.setitem(sys.modules, "pytesseract", _fake_pytesseract(data))

    page = TesseractOcr(_settings()).recognize(_image(), scale=1.0)

    assert [word.text for word in page.words] == ["А"]


def test_tesseract_passes_keywords_to_pytesseract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/tesseract")
    calls: list[dict[str, Any]] = []

    def image_to_data(*args: Any, **kwargs: Any) -> dict[str, list[Any]]:
        calls.append(kwargs)
        return {
            "text": [],
            "conf": [],
            "left": [],
            "top": [],
            "width": [],
            "height": [],
        }

    fake = SimpleNamespace(
        image_to_data=image_to_data,
        Output=SimpleNamespace(DICT="dict"),
    )
    monkeypatch.setitem(sys.modules, "pytesseract", fake)

    TesseractOcr(_settings(lang="rus", psm=11, timeout=7.5)).recognize(
        _image(),
        scale=1.0,
    )

    assert calls == [
        {
            "lang": "rus",
            "config": "--psm 11",
            "timeout": 7.5,
            "output_type": "dict",
        }
    ]


def test_tesseract_without_binary_raises_exact_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("shutil.which", lambda name: None)

    with pytest.raises(OcrUnavailable) as error:
        TesseractOcr(_settings())

    assert str(error.value) == (
        "tesseract не найден: sudo apt install tesseract-ocr tesseract-ocr-rus"
    )


def test_vlm_sends_image_and_returns_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": "Строка 1\nСтрока 2",
                        }
                    }
                ]
            },
        )

    page = VlmOcr(
        _settings(engine="vlm", model="vision-model"),
        transport=httpx.MockTransport(handler),
    ).recognize(_image(), scale=3.0)

    assert page.engine == "vlm"
    assert page.words == []
    assert page.text == "Строка 1\nСтрока 2"
    assert len(seen) == 1
    request = seen[0]
    assert request.url.path == "/v1/chat/completions"

    body = httpx._types  # noqa: F841
    import json

    payload = json.loads(request.content)
    assert payload["model"] == "vision-model"
    content = payload["messages"][0]["content"]
    assert content[0]["type"] == "text"
    assert content[0]["text"] == (
        "Перепиши весь текст страницы без изменений; "
        "таблицы — в Markdown; ничего не добавляй и не исправляй"
    )
    assert content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")


def test_vlm_downscales_large_image_before_request() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "ok"}}]},
        )

    VlmOcr(
        _settings(engine="vlm", model="vision-model", max_px=100),
        transport=httpx.MockTransport(handler),
    ).recognize(_image(width=400, height=200), scale=1.0)

    import json

    payload = json.loads(seen[0].content)
    url = payload["messages"][0]["content"][1]["image_url"]["url"]
    raw = base64.b64decode(url.split(",", 1)[1])
    with Image.open(io.BytesIO(raw)) as image:
        assert max(image.size) == 100


def test_vlm_without_model_raises_exact_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(OcrUnavailable) as error:
        VlmOcr(_settings(engine="vlm", model=""))

    assert str(error.value) == "для OCR через модель задайте TENDER_OCR_MODEL"


def test_vlm_http_error_raises_ocr_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "boom"})

    with pytest.raises(OcrUnavailable) as error:
        VlmOcr(
            _settings(engine="vlm", model="vision-model"),
            transport=httpx.MockTransport(handler),
        ).recognize(_image(), scale=1.0)

    assert "HTTP 500" in str(error.value)


def test_make_ocr_returns_cached_tesseract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/tesseract")
    monkeypatch.setitem(
        sys.modules,
        "pytesseract",
        _fake_pytesseract(
            {
                "text": [],
                "conf": [],
                "left": [],
                "top": [],
                "width": [],
                "height": [],
            }
        ),
    )

    engine = make_ocr(_settings(engine="tesseract"))

    assert isinstance(engine, CachedOcr)
    assert engine.name == "tesseract"


def test_make_ocr_returns_cached_vlm() -> None:
    engine = make_ocr(_settings(engine="vlm", model="vision-model"))

    assert isinstance(engine, CachedOcr)
    assert engine.name == "vlm"
