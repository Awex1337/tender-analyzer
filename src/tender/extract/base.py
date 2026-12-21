"""Базовые модели разбора документов пакета тендера.

Здесь описываются «трудные» ячейки (текст, который не удалось разобрать на
позиции), работы ВОР и общий результат разбора документа.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from tender.schema import Position

__all__ = ["ExtractResult", "HardCell", "MachineItem", "WorkItem", "snippet"]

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
