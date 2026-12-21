"""OCR-движки для страниц PDF: Tesseract и внешняя мультимодальная модель."""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import io
import json
import shutil
from pathlib import Path
from typing import Any, Protocol

import httpx
from PIL import Image
from pydantic import BaseModel, Field

from tender.config import OcrSettings, ocr_cache_dir
from tender.pdf.layout import Rule, Word, layout_text

__all__ = [
    "CachedOcr",
    "OcrEngine",
    "OcrPage",
    "OcrUnavailable",
    "TesseractOcr",
    "VlmOcr",
    "make_ocr",
    "remove_lines",
    "render_page",
]


class OcrUnavailable(RuntimeError):
    """OCR-движок недоступен в текущем окружении."""


class OcrPage(BaseModel):
    """Результат OCR одной страницы.

    Attributes:
        words: Слова с координатами в пунктах PDF (``top`` от верха листа); у движка
            ``vlm`` слов нет.
        text: Текст страницы (у ``vlm`` — Markdown).
        engine: Имя движка.
        h_rules: Горизонтальные линии таблиц, найденные на картинке (в пунктах).
        v_rules: Вертикальные линии таблиц, найденные на картинке (в пунктах).
    """

    words: list[Word] = Field(default_factory=list)
    text: str = ""
    engine: str
    h_rules: list[Rule] = Field(default_factory=list)
    v_rules: list[Rule] = Field(default_factory=list)


class OcrEngine(Protocol):
    """Соглашение OCR-движка."""

    name: str

    def recognize(self, image: Image.Image, scale: float = 1.0) -> OcrPage:
        """Распознать картинку страницы; ``scale`` — пикселей на пункт PDF."""


#: Предел пикселей картинки страницы: ограничение Pillow и память.
MAX_PIXELS = 80_000_000


def render_page(path: Path | str, number: int, dpi: int) -> tuple[Image.Image, float]:
    """Отрисовать страницу PDF в картинку через pypdfium2.

    Если при ``dpi`` картинка больше :data:`MAX_PIXELS`, масштаб уменьшается.

    Args:
        path: Путь к PDF.
        number: Номер страницы, начиная с 1.
        dpi: Разрешение, точек на дюйм.

    Returns:
        Пара ``(картинка, масштаб)``; масштаб — пикселей на пункт PDF.
    """
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(str(path))
    try:
        page = pdf[number - 1]
        width, height = page.get_size()
        scale = dpi / 72
        if width * height * scale * scale > MAX_PIXELS:
            scale = (MAX_PIXELS / (width * height)) ** 0.5
        image = page.render(scale=scale).to_pil()
        page.close()
    finally:
        pdf.close()
    return image, scale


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


#: Тёмный пиксель: яркость ниже порога (0 — чёрный, 255 — белый).
_DARK = 160

#: Минимальная длина линии таблицы, в пунктах: буквы таких длинных штрихов не дают.
LINE_MIN_PT = 25.0


def _long_runs(mask: Any, length: int) -> Any:
    """Пиксели, входящие в горизонтальные серии тёмных пикселей длиной не меньше ``length``."""
    import numpy as np

    rows, cols = mask.shape
    if cols < length:
        return np.zeros_like(mask)
    zeros = np.zeros((rows, 1), dtype=np.int32)
    total = np.concatenate([zeros, np.cumsum(mask, axis=1, dtype=np.int32)], axis=1)
    full = (total[:, length:] - total[:, :-length]) == length  # окно целиком тёмное
    starts = np.concatenate([zeros, np.cumsum(full, axis=1, dtype=np.int32)], axis=1)
    index = np.arange(cols)
    low = np.clip(index - length + 1, 0, None)
    high = np.clip(index + 1, 0, full.shape[1])
    return (starts[:, high] - starts[:, low]) > 0


def _segments(mask: Any, scale: float, horizontal: bool) -> list[Rule]:
    """Отрезки линий по маске: соседние ряды пикселей (толщина линии) — одна линия."""
    import numpy as np

    data = mask if horizontal else mask.T
    open_: list[list[float]] = []  # [ряд_первый, ряд_последний, начало, конец]
    done: list[list[float]] = []
    for row in np.flatnonzero(data.any(axis=1)):
        line = data[row].astype(np.int8)
        edges = np.flatnonzero(np.diff(np.concatenate([[0], line, [0]])))
        pieces = list(zip(edges[::2], edges[1::2] - 1, strict=False))
        still: list[list[float]] = []
        for item in open_:
            if item[1] < row - 1:
                done.append(item)
            else:
                still.append(item)
        open_ = still
        for start, end in pieces:
            for item in open_:
                if item[1] == row - 1 and start <= item[3] and end >= item[2]:
                    item[1] = row
                    item[2] = min(item[2], start)
                    item[3] = max(item[3], end)
                    break
            else:
                open_.append([row, row, start, end])
    done.extend(open_)
    rules = []
    for first, last, start, end in done:
        across = (first + last) / 2 / scale
        if horizontal:
            rules.append(Rule(x0=start / scale, x1=end / scale, top=across, bottom=across))
        else:
            rules.append(Rule(x0=across, x1=across, top=start / scale, bottom=end / scale))
    return rules


def remove_lines(image: Image.Image, scale: float) -> tuple[Image.Image, list[Rule], list[Rule]]:
    """Стереть с картинки линии таблиц и вернуть их отрезками.

    Линии сетки мешают tesseract читать текст в ячейках, поэтому длинные (не
    короче :data:`LINE_MIN_PT`) горизонтальные и вертикальные серии тёмных
    пикселей закрашиваются белым. Найденные линии возвращаются в пунктах PDF —
    по ним таблицы скана разбираются так же, как таблицы с линиями в PDF.

    Args:
        image: Картинка страницы.
        scale: Пикселей на пункт PDF.

    Returns:
        Тройка ``(очищенная картинка, горизонтальные линии, вертикальные линии)``.
    """
    import numpy as np

    gray = np.asarray(image.convert("L"))
    dark = gray < _DARK
    length = max(10, int(round(LINE_MIN_PT * scale)))
    horizontal = _long_runs(dark, length)
    vertical = _long_runs(dark.T, length).T
    clean = gray.copy()
    clean[horizontal | vertical] = 255
    return (
        Image.fromarray(clean),
        _segments(horizontal, scale, horizontal=True),
        _segments(vertical, scale, horizontal=False),
    )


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

        image, h_rules, v_rules = remove_lines(image, scale)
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

        return OcrPage(
            words=words,
            text=layout_text(words),
            engine=self.name,
            h_rules=h_rules,
            v_rules=v_rules,
        )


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

        return OcrPage(words=[], text=text, engine=self.name)


class CachedOcr:
    """OCR-движок с рендером страниц и кэшем результатов на диске.

    Файл кэша: ``<cache_dir>/<sha256>-p<N>-<движок>-<8 символов хеша настроек>.json``;
    битый файл кэша не мешает: страница распознаётся заново и файл перезаписывается.
    """

    def __init__(self, engine: OcrEngine, cache_dir: Path, settings: OcrSettings) -> None:
        self.engine = engine
        self.name = engine.name
        self.cache_dir = Path(cache_dir)
        self.settings = settings
        payload = json.dumps(dataclasses.asdict(settings), sort_keys=True, ensure_ascii=False)
        self._settings_hash = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:8]

    def cache_path(self, sha256: str, number: int) -> Path:
        """Путь к файлу кэша страницы."""
        return self.cache_dir / f"{sha256}-p{number}-{self.name}-{self._settings_hash}.json"

    def page(self, path: Path | str, sha256: str, number: int) -> OcrPage:
        """Распознать страницу ``number`` файла ``path`` (с кэшем по ``sha256``)."""
        cached = self.cache_path(sha256, number)
        if cached.is_file():
            try:
                return OcrPage.model_validate_json(cached.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass  # битый кэш: распознаём заново
        image, scale = render_page(path, number, self.settings.dpi)
        result = self.engine.recognize(image, scale)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        cached.write_text(result.model_dump_json(), encoding="utf-8")
        return result


def make_ocr(settings: OcrSettings) -> CachedOcr | None:
    """Создать OCR по настройкам: ``none`` — ``None``, иначе движок с кэшем.

    Raises:
        OcrUnavailable: Движок не может работать (нет tesseract, не задана модель).
    """
    if settings.engine == "none":
        return None
    if settings.engine == "tesseract":
        engine: OcrEngine = TesseractOcr(settings)
    elif settings.engine == "vlm":
        engine = VlmOcr(settings)
    else:
        raise ValueError(f"неизвестный OCR-движок: {settings.engine}")
    return CachedOcr(engine, ocr_cache_dir(), settings)
