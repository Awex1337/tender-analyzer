"""Базовые модели разбора документов пакета тендера.

Здесь описываются «трудные» ячейки (текст, который не удалось разобрать на
позиции), работы ВОР и общий результат разбора документа.
"""

from __future__ import annotations

from pydantic import BaseModel, Field
from rapidfuzz import fuzz

from tender.normalize import norm_text
from tender.schema import Position

__all__ = ["ExtractResult", "HardCell", "MachineItem", "WorkItem", "name_similarity", "snippet"]

# Максимальная длина сниппета в ``SourceRef``.
_SNIPPET_LIMIT = 300


class HardCell(BaseModel):
    """Ячейка документа, текст которой не удалось разобрать на позиции."""

    cell_id: str
    text: str
    file: str = ""
    sheet: str | None = None
    table: int | None = None
    section: str | None = None
    work_name: str | None = None
    row: int | None = None


class WorkItem(BaseModel):
    """Строка ведомости объёмов работ (без привязки к конкретному материалу)."""

    name: str
    unit: str | None = None
    quantity: float | None = None
    file: str = ""
    sheet: str | None = None
    section: str | None = None
    row: int | None = None
    materials_ref: list[int] = Field(default_factory=list)


class MachineItem(BaseModel):
    """Строка таблицы машин и механизмов (не поставка, а привлечённая техника)."""

    name: str
    mark: str | None = None
    quantity: float | None = None
    purpose: str | None = None
    file: str = ""
    table: int | None = None
    row: int | None = None


class ExtractResult(BaseModel):
    """Результат разбора одного документа пакета тендера."""

    positions: list[Position] = Field(default_factory=list)
    hard_cells: list[HardCell] = Field(default_factory=list)
    works: list[WorkItem] = Field(default_factory=list)
    machines: list[MachineItem] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    # Демонтируемое оборудование: не поставка, а разбор существующего.
    dismantled: list[Position] = Field(default_factory=list)
    # Счётчики разбора; отсутствующий ключ считается нулём.
    stats: dict[str, int] = Field(default_factory=dict)


def snippet(text: str) -> str:
    """Обрезанный по краям текст не длиннее 300 символов."""
    return text.strip()[:_SNIPPET_LIMIT]


#: Длина основы слова при сравнении наименования с текстом: окончания падежей
#: («комплект» / «комплекта») не должны мешать сравнению.
_STEM = 4



def _stems(text: str) -> str:
    """Текст для сравнения: нормализован, буквенные слова обрезаны до основы."""
    tokens = []
    for token in norm_text(text).split():
        token = token.strip(".,;:()«»\"'")
        if not token:
            continue
        tokens.append(token[:_STEM] if token.isalpha() else token)
    return " ".join(tokens)


def name_similarity(name: str, text: str) -> float:
    """Сходство наименования с исходным текстом, 0–100, без учёта окончаний слов.

    Модель часто ставит слова в именительный падеж («Комплект ЗИП» при тексте
    «поставку комплекта ЗИП»), поэтому буквенные слова сравниваются по первым
    четырём буквам; числа и марки — целиком. Сравнение — ``fuzz.token_set_ratio``.
    """
    return fuzz.token_set_ratio(_stems(name), _stems(text))
