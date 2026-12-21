from __future__ import annotations

from typing import Any

import pytest

from tender.assemble.classify import CategoryItem, CategoryResponse, classify_positions
from tender.llm.client import LLMUnavailable
from tender.schema import Category, Position


class FakeLLM:
    """Клиент, отвечающий заготовленным JSON и считающий вызовы."""

    def __init__(
        self,
        response: CategoryResponse | None = None,
        error: Exception | None = None,
    ) -> None:
        self.response = response
        self.error = error
        self.calls = 0
        self.last_user: str | None = None

    def extract_json(
        self, system: str, user: str, schema: dict, model_cls: type
    ) -> Any:
        self.calls += 1
        self.last_user = user
        if self.error is not None:
            raise self.error
        assert model_cls is CategoryResponse
        return self.response


def test_dictionary_precedence_over_existing_category() -> None:
    """Словарь важнее уже указанной категории позиции."""
    positions = [
        Position(name="Шкаф управления", category=Category.MATERIAL),
        Position(name="Кабель силовой", category=Category.EQUIPMENT),
    ]

    resolved = classify_positions(positions)

    assert positions[0].category == Category.EQUIPMENT
    assert positions[1].category == Category.MATERIAL
    assert resolved == []


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Шкаф с клеммами", Category.EQUIPMENT),
        ("Клемма для шкафа", Category.MATERIAL),
    ],
)
def test_first_matching_word_wins(name: str, expected: Category) -> None:
    """Категорию задаёт первое совпавшее слово, а не самое длинное ключевое."""
    positions = [Position(name=name)]

    resolved = classify_positions(positions)

    assert positions[0].category == expected
    assert resolved == []


def test_model_fallback_sets_category_and_flag() -> None:
    """Модель классифицирует неизвестные названия и помечает их флагом."""
    positions = [
        Position(name="Предмет А"),
        Position(name="Предмет Б"),
    ]
    llm = FakeLLM(
        response=CategoryResponse(
            items=[
                CategoryItem(id=1, category=Category.EQUIPMENT),
                CategoryItem(id=2, category=Category.MATERIAL),
            ]
        )
    )

    resolved = classify_positions(positions, llm=llm)

    assert positions[0].category == Category.EQUIPMENT
    assert positions[1].category == Category.MATERIAL
    assert positions[0].flags == ["category_llm"]
    assert positions[1].flags == ["category_llm"]
    assert resolved == ["Предмет А", "Предмет Б"]
    assert llm.calls == 1
    assert "1. Предмет А" in (llm.last_user or "")
    assert "2. Предмет Б" in (llm.last_user or "")


def test_model_error_uses_material_and_appends_warning() -> None:
    """Ошибка модели относит позиции к материалам и добавляет предупреждение."""
    positions = [Position(name="Предмет без словарного признака")]
    warnings: list[str] = []
    llm = FakeLLM(error=LLMUnavailable("нет сервера"))

    resolved = classify_positions(positions, llm=llm, warnings=warnings)

    assert positions[0].category == Category.MATERIAL
    assert positions[0].flags == []
    assert resolved == ["Предмет без словарного признака"]
    assert warnings == ["LLM-классификация недоступна, позиции отнесены к материалам"]


def test_without_model_unknown_positions_become_material() -> None:
    """Без модели неизвестное название относится к материалам."""
    positions = [Position(name="Предмет без словарного признака")]

    resolved = classify_positions(positions)

    assert positions[0].category == Category.MATERIAL
    assert resolved == []


@pytest.mark.parametrize(
    ("group", "expected"),
    [
        ("Оборудование", Category.EQUIPMENT),
        ("Материалы", Category.MATERIAL),
    ],
)
def test_group_category_has_highest_precedence(group: str, expected: Category) -> None:
    """Заголовок группы важнее словаря и модели."""
    positions = [Position(name="Клемма зажимная", group=group)]
    llm = FakeLLM(
        response=CategoryResponse(
            items=[CategoryItem(id=1, category=Category.MATERIAL)]
        )
    )

    resolved = classify_positions(positions, llm=llm)

    assert positions[0].category == expected
    assert resolved == []
    assert llm.calls == 0
