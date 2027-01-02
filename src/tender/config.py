"""Configuration helpers for the tender analyzer.

The module exposes pure functions only: no global state, no caching and no
filesystem side effects (nothing is created on disk).
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from pathlib import Path

#: Environment variable that overrides the default data directory location.
DATA_DIR_ENV_VAR = "TENDER_DATA_DIR"

#: Data directory used when ``TENDER_DATA_DIR`` is unset or empty.
DEFAULT_DATA_DIR = "~/tender-data"

# Переменные окружения с настройками LLM и их значения по умолчанию.
LLM_PROVIDER_ENV_VAR = "TENDER_LLM_PROVIDER"
LLM_BASE_ENV_VAR = "TENDER_LLM_BASE"
LLM_MODEL_ENV_VAR = "TENDER_LLM_MODEL"
LLM_MAX_CHARS_ENV_VAR = "TENDER_LLM_MAX_CHARS"
LLM_TIMEOUT_ENV_VAR = "TENDER_LLM_TIMEOUT"

LM_STUDIO_BASE = "http://localhost:1234/v1"
LM_STUDIO_TIMEOUT = 300.0
DEFAULT_LLM_BASE = "http://localhost:8080/v1"
DEFAULT_LLM_MODEL = "qwen4-35b-a3b-ud-iq4_xs"
DEFAULT_LLM_MAX_CHARS = 40000
DEFAULT_LLM_TIMEOUT = 180.0

# Переменные окружения с настройками OCR и их значения по умолчанию.
OCR_ENGINE_ENV_VAR = "TENDER_OCR"
OCR_LANG_ENV_VAR = "TENDER_OCR_LANG"
OCR_DPI_ENV_VAR = "TENDER_OCR_DPI"
OCR_PSM_ENV_VAR = "TENDER_OCR_PSM"
OCR_MIN_CONF_ENV_VAR = "TENDER_OCR_MIN_CONF"
OCR_TIMEOUT_ENV_VAR = "TENDER_OCR_TIMEOUT"
OCR_MODEL_ENV_VAR = "TENDER_OCR_MODEL"
OCR_BASE_ENV_VAR = "TENDER_OCR_BASE"
OCR_MAX_PX_ENV_VAR = "TENDER_OCR_MAX_PX"

OCR_ENGINES = ("tesseract", "vlm", "none")
DEFAULT_OCR_ENGINE = "tesseract"
DEFAULT_OCR_LANG = "rus+eng"
DEFAULT_OCR_DPI = 300
DEFAULT_OCR_PSM = 6
DEFAULT_OCR_MIN_CONF = 20.0
DEFAULT_OCR_TIMEOUT = 600.0
DEFAULT_OCR_MODEL = ""
DEFAULT_OCR_MAX_PX = 2048


def data_dir() -> Path:
    """Return the root directory with tender data.

    The location is read from the ``TENDER_DATA_DIR`` environment variable on
    every call. If the variable is missing, empty or contains only whitespace,
    ``~/tender-data`` is used instead. The returned path is expanded via
    :meth:`pathlib.Path.expanduser` but is never created.

    Returns:
        Path to the data directory (may not exist yet).
    """
    configured = os.environ.get(DATA_DIR_ENV_VAR)
    if not configured or not configured.strip():
        return Path(DEFAULT_DATA_DIR).expanduser()
    return Path(configured).expanduser()


def gold_dir() -> Path:
    """Return the directory with golden reference sheets.

    Returns:
        ``data_dir() / "gold"``.
    """
    return data_dir() / "gold"


def work_dir(slug: str) -> Path:
    """Return the working directory of a single tender.

    The directory is not created: the caller decides when to make it.

    Args:
        slug: Name of the tender (folder inside ``<data_dir>/work``).

    Returns:
        ``data_dir() / "work" / slug``.
    """
    return data_dir() / "work" / slug


def llm_cache_dir() -> Path:
    """Return the directory with the LLM response cache.

    The directory is not created.

    Returns:
        ``data_dir() / "cache" / "llm"``.
    """
    return data_dir() / "cache" / "llm"


@dataclass(frozen=True, slots=True)
class LLMSettings:
    """Immutable settings of the LLM endpoint.

    Attributes:
        base_url: Base URL of the OpenAI-compatible endpoint.
        model: Name of the model.
        max_chars: Maximum length of the prompt in characters.
        timeout: Request timeout in seconds.
    """

    base_url: str
    model: str
    max_chars: int
    timeout: float
    provider: str = "lmstudio"


def _env_str(name: str, default: str) -> str:
    """Value of the environment variable ``name`` or ``default`` when it is empty."""
    configured = os.environ.get(name)
    if not configured or not configured.strip():
        return default
    return configured.strip()


def _env_int(name: str, default: int) -> int:
    """Integer value of the environment variable ``name`` or ``default`` when it is empty."""
    configured = _env_str(name, "")
    if not configured:
        return default
    try:
        return int(configured)
    except ValueError:
        raise ValueError(
            f"Переменная {name} должна быть целым числом, получено: {configured!r}"
        ) from None


def _env_float(name: str, default: float) -> float:
    """Float value of the environment variable ``name`` or ``default`` when it is empty."""
    configured = _env_str(name, "")
    if not configured:
        return default
    try:
        return float(configured)
    except ValueError:
        raise ValueError(
            f"Переменная {name} должна быть числом, получено: {configured!r}"
        ) from None


def llm_settings() -> LLMSettings:
    """Read the LLM settings from the environment on every call.

    An unset or empty variable means the default value. Nothing is read at
    import time, so tests may change the environment between calls.

    Returns:
        Settings of the LLM endpoint.

    Raises:
        ValueError: A numeric variable holds a non-numeric value.
    """
    default = server_defaults(_env_str(LLM_PROVIDER_ENV_VAR, "strata").lower())
    settings = LLMSettings(
        base_url=_env_str(LLM_BASE_ENV_VAR, default.base_url),
        model=_env_str(LLM_MODEL_ENV_VAR, default.model),
        max_chars=_env_int(LLM_MAX_CHARS_ENV_VAR, default.max_chars),
        timeout=_env_float(LLM_TIMEOUT_ENV_VAR, default.timeout),
        provider=default.provider,
    )
    if settings.provider == "strata" and settings.model == "auto":
        raise ValueError("Для Strata укажите точное имя модели.")
    if not math.isfinite(settings.timeout) or settings.timeout <= 0 or settings.max_chars <= 0:
        raise ValueError("Предел ожидания и размер запроса должны быть положительными.")
    return settings


def server_defaults(provider: str) -> LLMSettings:
    """Предустановки без чтения окружения, в том числе для контрольного замера."""
    if provider == "strata":
        return LLMSettings(DEFAULT_LLM_BASE, DEFAULT_LLM_MODEL, DEFAULT_LLM_MAX_CHARS,
                           DEFAULT_LLM_TIMEOUT, provider)
    if provider == "lmstudio":
        return LLMSettings(LM_STUDIO_BASE, "auto", DEFAULT_LLM_MAX_CHARS,
                           LM_STUDIO_TIMEOUT, provider)
    raise ValueError("TENDER_LLM_PROVIDER должен быть strata или lmstudio.")


@dataclass(frozen=True, slots=True)
class OcrSettings:
    """Неизменяемые настройки OCR.

    Attributes:
        engine: Движок: ``"tesseract"``, ``"vlm"`` или ``"none"`` (OCR отключён).
        lang: Языки Tesseract, например ``"rus+eng"``.
        dpi: Разрешение рендера страницы, точек на дюйм.
        psm: Режим разметки страницы Tesseract.
        min_conf: Минимальная достоверность слова Tesseract (0..100).
        timeout: Таймаут распознавания одной страницы, секунды.
        model: Имя модели с картинками для ``vlm``; пусто — не настроено.
        base: Базовый URL OpenAI-совместимого сервера для ``vlm``.
        max_px: Длинная сторона картинки для ``vlm``, пиксели.
    """

    engine: str = DEFAULT_OCR_ENGINE
    lang: str = DEFAULT_OCR_LANG
    dpi: int = DEFAULT_OCR_DPI
    psm: int = DEFAULT_OCR_PSM
    min_conf: float = DEFAULT_OCR_MIN_CONF
    timeout: float = DEFAULT_OCR_TIMEOUT
    model: str = DEFAULT_OCR_MODEL
    base: str = LM_STUDIO_BASE
    max_px: int = DEFAULT_OCR_MAX_PX


def ocr_cache_dir() -> Path:
    """Папка кэша OCR: ``<data_dir>/cache/ocr``."""
    return data_dir() / "cache" / "ocr"


def ocr_settings() -> OcrSettings:
    """Прочитать настройки OCR из окружения при каждом вызове.

    Пустая или незаданная переменная означает значение по умолчанию.
    ``TENDER_OCR_BASE`` не зависит от адреса текстовой модели.

    Returns:
        Настройки OCR.

    Raises:
        ValueError: Неизвестный движок в ``TENDER_OCR`` или нечисловое значение
            числовой переменной.
    """
    engine = _env_str(OCR_ENGINE_ENV_VAR, DEFAULT_OCR_ENGINE).lower()
    if engine not in OCR_ENGINES:
        raise ValueError(
            f"{OCR_ENGINE_ENV_VAR}={engine!r}: допустимые значения — "
            + ", ".join(OCR_ENGINES)
        )
    return OcrSettings(
        engine=engine,
        lang=_env_str(OCR_LANG_ENV_VAR, DEFAULT_OCR_LANG),
        dpi=_env_int(OCR_DPI_ENV_VAR, DEFAULT_OCR_DPI),
        psm=_env_int(OCR_PSM_ENV_VAR, DEFAULT_OCR_PSM),
        min_conf=_env_float(OCR_MIN_CONF_ENV_VAR, DEFAULT_OCR_MIN_CONF),
        timeout=_env_float(OCR_TIMEOUT_ENV_VAR, DEFAULT_OCR_TIMEOUT),
        model=_env_str(OCR_MODEL_ENV_VAR, DEFAULT_OCR_MODEL),
        base=_env_str(OCR_BASE_ENV_VAR, LM_STUDIO_BASE),
        max_px=_env_int(OCR_MAX_PX_ENV_VAR, DEFAULT_OCR_MAX_PX),
    )
