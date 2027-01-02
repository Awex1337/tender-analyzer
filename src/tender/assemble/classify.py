"""Классификация позиций тендерного перечня на оборудование и материалы."""

from __future__ import annotations

from collections import deque
import re
import tomllib
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, Field

from tender.llm.client import LLMResponseError, LLMUnavailable, PromptTooLarge
from tender.llm.prompts import load_prompt
from tender.normalize import norm_text
from tender.schema import Category, Position

__all__ = ["classify_positions"]

_CATEGORIES_PATH = Path(__file__).resolve().parent.parent / "data" / "categories.toml"
_WORD_RE = re.compile(r"[а-яa-z][а-яa-z-]*")
_BATCH_SIZE = 40
_MODEL_ERROR = "LLM-классификация недоступна, позиции отнесены к материалам"


class _LLM(Protocol):
    """Минимальный протокол LLM-клиента для классификации."""

    def extract_json(
        self, system: str, user: str, schema: dict, model_cls: type[BaseModel]
    ) -> BaseModel:
        """Вернуть проверенный ответ модели по схеме."""


class CategoryItem(BaseModel):
    """Одна категория из ответа модели."""

    id: int = Field(ge=1)
    category: Category


class CategoryResponse(BaseModel):
    """Ответ модели со списком категорий."""

    items: list[CategoryItem] = Field(default_factory=list)


_CATEGORY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer", "minimum": 1},
                    "category": {"type": "string", "enum": ["equipment", "material"]},
                },
                "required": ["id", "category"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["items"],
    "additionalProperties": False,
}


def _load_category_words() -> dict[Category, list[str]]:
    """Прочитать начала слов из ``categories.toml``."""
    with _CATEGORIES_PATH.open("rb") as stream:
        data = tomllib.load(stream)

    result: dict[Category, list[str]] = {}
    for category in Category:
        words = data.get(category.value, [])
        result[category] = [norm_text(word) for word in words if norm_text(word)]
    return result


_CATEGORY_WORDS = _load_category_words()


def _name_words(name: str) -> list[str]:
    """Выделить нормализованные слова названия по регулярному выражению."""
    return _WORD_RE.findall(norm_text(name))


def _dictionary_category(name: str) -> Category | None:
    """Найти категорию по первому слову названия, совпавшему со словарём.

    Внутри одного слова выбирается самый длинный подходящий ключ; слова после
    первого совпавшего не рассматриваются.
    """
    for word in _name_words(name):
        best_key = ""
        best_category: Category | None = None
        for category, words in _CATEGORY_WORDS.items():
            for key in words:
                if word.startswith(key) and len(key) > len(best_key):
                    best_key = key
                    best_category = category
        if best_category is not None:
            return best_category

    return None


def _group_category(name: str) -> Category | None:
    """Определить категорию по началу названия группы."""
    normalized = norm_text(name)
    if normalized.startswith("оборудован"):
        return Category.EQUIPMENT
    if normalized.startswith("материал"):
        return Category.MATERIAL
    return None


def _mark_model(position: Position) -> None:
    """Пометить позицию флагом ``category_llm``."""
    if "category_llm" not in position.flags:
        position.flags.append("category_llm")


def _model_categories(
    positions: list[Position],
    llm: _LLM,
    warnings: list[str] | None,
) -> None:
    """Запросить категории модели партиями и применить ответы."""
    system = load_prompt("category")

    pending = deque(positions[i:i + _BATCH_SIZE] for i in range(0, len(positions), _BATCH_SIZE))
    while pending:
        batch = pending.popleft()
        user = "\n".join(
            f"{index}. {position.name}" for index, position in enumerate(batch, start=1)
        )

        try:
            response = llm.extract_json(system, user, _CATEGORY_SCHEMA, CategoryResponse)
        except (LLMUnavailable, PromptTooLarge, LLMResponseError) as error:
            if isinstance(error, PromptTooLarge) and error.state.retry(pending, batch):
                continue
            if warnings is not None:
                warnings.append(_MODEL_ERROR)
            for position in batch:
                position.category = Category.MATERIAL
            continue

        seen_ids: set[int] = set()
        for item in response.items:
            if item.id < 1 or item.id > len(batch) or item.id in seen_ids:
                continue
            seen_ids.add(item.id)
            position = batch[item.id - 1]
            position.category = item.category
            _mark_model(position)


def classify_positions(
    positions: list[Position],
    llm: _LLM | None = None,
    warnings: list[str] | None = None,
) -> list[str]:
    """Назначить категории позициям и вернуть названия, определённые моделью.

    Порядок определения категории: заголовок группы, словарь, уже указанная
    категория, модель, затем ``material``.
    """
    resolved_by_model: list[str] = []
    model_positions: list[Position] = []

    for position in positions:
        group = _group_category(position.group or "")
        if group is not None:
            position.category = group
            continue

        dictionary = _dictionary_category(position.name)
        if dictionary is not None:
            position.category = dictionary
            continue

        if position.category is not None:
            continue

        if llm is not None:
            model_positions.append(position)
        else:
            position.category = Category.MATERIAL

    if llm is not None and model_positions:
        _model_categories(model_positions, llm, warnings)
        resolved_by_model = [position.name for position in model_positions]

    for position in positions:
        if position.category is None:
            position.category = Category.MATERIAL

    return resolved_by_model
