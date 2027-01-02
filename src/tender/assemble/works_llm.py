"""Спорные строки: поставка это, работа или машина, решает локальная модель.

Модель только перекладывает строку из одной части перечня в другую и ставит пометку.
Удалить строку она не может, а без её ответа строка остаётся на месте.
"""

from __future__ import annotations

from collections import deque
from enum import Enum
from typing import Any, Protocol

from pydantic import BaseModel, Field

from tender.assemble.works import JobSplit, as_job
from tender.llm.client import LLMResponseError, LLMUnavailable, PromptTooLarge
from tender.llm.prompts import load_prompt
from tender.normalize import norm_text
from tender.schema import KIND_LLM, Position
from tender.work_words import JobKind

__all__ = ["ask_kinds"]

_BATCH_SIZE = 40
_TITLE_LIMIT = 120
_MODEL_ERROR = "Модель не ответила, вид спорных строк (работа или поставка) не уточнён"


class _LLM(Protocol):
    """Минимальный протокол LLM-клиента."""

    def extract_json(
        self, system: str, user: str, schema: dict, model_cls: type[BaseModel]
    ) -> BaseModel:
        """Вернуть проверенный ответ модели по схеме."""


class RowKind(str, Enum):
    """Вид строки в ответе модели."""

    EQUIPMENT = "equipment"
    MATERIAL = "material"
    WORK = "work"
    MACHINE = "machine"


class KindItem(BaseModel):
    """Вид одной строки."""

    id: int = Field(ge=1)
    kind: RowKind


class KindResponse(BaseModel):
    """Ответ модели."""

    items: list[KindItem] = Field(default_factory=list)


_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer", "minimum": 1},
                    "kind": {"type": "string", "enum": [kind.value for kind in RowKind]},
                },
                "required": ["id", "kind"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["items"],
    "additionalProperties": False,
}

_MOVES = {RowKind.WORK: JobKind.BUILD, RowKind.MACHINE: JobKind.MACHINE}


def _line(position: Position) -> str:
    """Строка для модели: название, единица и подпись таблицы."""
    parts = [" ".join(position.name.split())]
    if position.unit:
        parts.append(f"ед.: {position.unit}")
    title = " ".join((position.group or position.section or "").split())[:_TITLE_LIMIT]
    if title:
        parts.append(f"таблица: {title}")
    return " | ".join(parts)


def ask_kinds(split: JobSplit, llm: _LLM, warnings: list[str]) -> None:
    """Спросить модель о строках ``split.unclear`` и переложить работы и машины.

    Одинаковые строки спрашиваются один раз. Ошибка модели оставляет строки в поставке.
    """
    same: dict[str, list[Position]] = {}
    for position in split.unclear:
        same.setdefault(norm_text(_line(position)), []).append(position)
    groups = list(same.values())
    system = load_prompt("row_kind")
    moved: set[int] = set()
    pending = deque(groups[i:i + _BATCH_SIZE] for i in range(0, len(groups), _BATCH_SIZE))
    while pending:
        batch = pending.popleft()
        user = "\n".join(f"{number}. {_line(rows[0])}" for number, rows in enumerate(batch, start=1))
        try:
            answer = llm.extract_json(system, user, _SCHEMA, KindResponse)
        except LLMUnavailable:
            # Сервер молчит: следующие запросы тоже ждали бы ответа впустую.
            warnings.append(_MODEL_ERROR)
            break
        except (PromptTooLarge, LLMResponseError) as error:
            if isinstance(error, PromptTooLarge) and error.state.retry(pending, batch):
                continue
            warnings.append(_MODEL_ERROR)
            continue
        kinds = {item.id: item.kind for item in reversed(answer.items)}
        for number, rows in enumerate(batch, start=1):
            kind = _MOVES.get(kinds.get(number))
            if kind is None:
                continue
            for position in rows:
                job = as_job(position, kind)
                job.flags.append(KIND_LLM)
                split.jobs.append(job)
                moved.add(id(position))
    split.supply = [position for position in split.supply if id(position) not in moved]
    split.unclear = []
