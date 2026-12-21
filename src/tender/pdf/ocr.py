"""OCR-движки для страниц PDF: Tesseract и внешняя мультимодальная модель."""

from __future__ import annotations

import base64
import io
import shutil
from typing import Any, Protocol

import httpx
from PIL import Image

from tender.config import OcrSettings
from tender.pdf.layout import Word, group_lines, layout_text

__all__ = [
    "CachedOcr",
    "OcrEngine",
    "OcrPage",
    "OcrUnavailable",
    "TesseractOcr",
    "VlmOcr",
    "make_ocr",
    "render_page",
]


class OcrUnavailable(RuntimeError):
    """OCR-движок недоступен в текущем окружении."""


class OcrPage:
    """Результат OCR одной страницы."""

    def __init__(
        self,
        words: list[Word],
        text: str,
        engine: str,
        raw_text: str | None = None,
    ) -> None:
        self.words = words
        self.text = text
        self.engine = engine
        self.raw_text = raw_text if raw_text is not None else text


class OcrEngine(Protocol):
    """Соглашение OCR-движка."""

    name: str

    def recognize(self, image: Image.Image, scale: float = 1.0) -> OcrPage:
        """Распознать изображение страницы."""


def render_page(page: Any, scale: float = 2.0) -> Image.Image:
    """Отрендерить страницу pdfplumber в растровое изображение."""
    return page.to_image(resolution=72 * scale).original


def _has_letter_or_digit(text: str) -> bool:
    """True, когда в тексте есть хотя бы одна буква или цифра."""
    return any(char.isalnum() for char in text)


def _as_float(value: Any) -> float | None:
    """Безопасно привести значение pytesseract к float."""
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _downscale(image: Image.Image, max_px: int) -> Image.Image:
    """Уменьшить изображение так, чтобы большая сторона была не больше ``max_px``."""
    width, height = image.size
    long_side = max(width, height)
    if long_side <= max_px:
        return image
    ratio = max_px / long_side
    size = (max(1, int(width * ratio)), max(1, int(height * ratio)))
    return image.resize(size, Image.Resampling.LANCZOS)


def _jpeg_data_url(image: Image.Image) -> str:
    """Закодировать изображение как JPEG в base64 data URL."""
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format="JPEG", quality=90)
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{encoded}"


class TesseractOcr:
    """OCR через системный бинарный файл ``tesseract``."""

    name = "tesseract"

    def __init__(self, settings: OcrSettings) -> None:
        if shutil.which("tesseract") is None:
            raise OcrUnavailable(
                "tesseract не найден: sudo apt install tesseract-ocr tesseract-ocr-rus"
            )
        self.settings = settings

    def recognize(self, image: Image.Image, scale: float = 1.0) -> OcrPage:
        """Распознать страницу через pytesseract и вернуть координаты слов."""
        import pytesseract

        data = pytesseract.image_to_data(
            image,
            lang=self.settings.lang,
            config=f"--psm {self.settings.psm}",
            timeout=self.settings.timeout,
            output_type=pytesseract.Output.DICT,
        )

        words: list[Word] = []
        count = len(data.get("text", []))
        for index in range(count):
            text = str(data["text"][index]).strip()
            if not text:
                continue

            confidence = _as_float(data["conf"][index])
            if confidence is None or confidence < self.settings.min_conf:
                continue

            if not _has_letter_or_digit(text):
                continue

            left = float(data["left"][index]) / scale
            top = float(data["top"][index]) / scale
            width = float(data["width"][index]) / scale
            height = float(data["height"][index]) / scale
            words.append(
                Word(
                    text=text,
                    x0=left,
                    x1=left + width,
                    top=top,
                    bottom=top + height,
                    size=height,
                )
            )

        return OcrPage(words=words, text=layout_text(words), engine=self.name)


class VlmOcr:
    """OCR через OpenAI-совместимый эндпоинт с мультимодальной моделью."""

    name = "vlm"

    def __init__(
        self,
        settings: OcrSettings,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not settings.model:
            raise OcrUnavailable("для OCR через модель задайте TENDER_OCR_MODEL")
        self.settings = settings
        self.transport = transport

    def recognize(self, image: Image.Image, scale: float = 1.0) -> OcrPage:
        """Отправить изображение страницы в модель и вернуть её текст."""
        del scale
        small = _downscale(image, self.settings.max_px)
        data_url = _jpeg_data_url(small)
        url = f"{self.settings.base.rstrip('/')}/chat/completions"
        payload = {
            "model": self.settings.model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": (
                                "Перепиши весь текст страницы без изменений; "
                                "таблицы — в Markdown; ничего не добавляй и не исправляй"
                            ),
                        },
                        {"type": "image_url", "image_url": {"url": data_url}},
                    ],
                }
            ],
        }

        try:
            with httpx.Client(transport=self.transport, timeout=self.settings.timeout) as client:
                response = client.post(url, json=payload)
                response.raise_for_status()
                body = response.json()
        except httpx.HTTPStatusError as error:
            raise OcrUnavailable(
                f"OCR через модель не удался: HTTP {error.response.status_code}"
            ) from error
        except (httpx.HTTPError, ValueError) as error:
            raise OcrUnavailable(f"OCR через модель недоступен: {error}") from error

        try:
            text = body["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as error:
            raise OcrUnavailable("OCR через модель вернул неожиданный ответ") from error

        if not isinstance(text, str):
            raise OcrUnavailable("OCR через модель вернул неожиданный ответ")

        return OcrPage(words=[], text=text, engine=self.name, raw_text=text)


class CachedOcr:
    """Обёртка OCR-движка с кэшем в памяти на время процесса."""

    def __init__(self, engine: OcrEngine) -> None:
        self.engine = engine
        self.name = engine.name
        self._cache: dict[tuple[int, int, float], OcrPage] = {}

    def recognize(self, image: Image.Image, scale: float = 1.0) -> OcrPage:
        """Распознать изображение, переиспользуя уже полученные результаты."""
        key = (image.width, image.height, scale)
        if key not in self._cache:
            self._cache[key] = self.engine.recognize(image, scale)
        return self._cache[key]


def make_ocr(settings: OcrSettings) -> CachedOcr:
    """Создать OCR-движок из настроек и обернуть его в :class:`CachedOcr`."""
    if settings.engine == "tesseract":
        engine: OcrEngine = TesseractOcr(settings)
    elif settings.engine == "vlm":
        engine = VlmOcr(settings)
    else:
        raise ValueError(f"неизвестный OCR-движок: {settings.engine}")
    return CachedOcr(engine)
