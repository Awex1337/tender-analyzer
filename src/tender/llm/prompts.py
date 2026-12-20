"""Загрузка текстовых промптов из каталога ``tender/prompts``.

Промпты лежат рядом с пакетом в файлах ``*.md`` на русском языке: так их удобно
править без пересборки кода, а :func:`load_prompt` собирает итоговый системный
текст из нескольких файлов.
"""

from __future__ import annotations

from pathlib import Path

__all__ = ["PROMPTS_DIR", "load_prompt"]

# Каталог с текстами промптов: ``src/tender/prompts``.
PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"


def load_prompt(name: str) -> str:
    """Прочитать текст промпта ``name`` из файла ``<name>.md``.

    Args:
        name: Имя промпта без расширения, например ``"common"``.

    Returns:
        Содержимое файла ``prompts/<name>.md`` в кодировке UTF-8.

    Raises:
        FileNotFoundError: Файла промпта нет в каталоге :data:`PROMPTS_DIR`.
    """
    path = PROMPTS_DIR / f"{name}.md"
    if not path.is_file():
        raise FileNotFoundError(f"файл промпта не найден: {path}")
    return path.read_text(encoding="utf-8")
