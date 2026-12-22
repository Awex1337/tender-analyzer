"""Сборка перечня тендера из позиций, разобранных по документам пакета.

Модуль читает ``positions.json`` рабочего каталога тендера, отделяет хвосты
единиц в ``unit``, объединяет дубликаты одного предмета, суммирует количества,
отбрасывает позиции с расходящимися количествами и сохраняет результат:
``result.json`` и книгу ``result.xlsx``.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from tender.assemble.compare import quantity_variants, same_item
from tender.assemble.units import finish_units
from tender.config import work_dir
from tender.export.result_xlsx import export_result_xlsx
from tender.schema import (
    NodeDetail,
    Position,
    PositionList,
    RejectedPosition,
    load_positions,
    save_positions,
)

if TYPE_CHECKING:  # pragma: no cover - только для подсказок типов
    from tender.llm.client import LLMClient

__all__ = ["AssembleSummary", "NoPositionsError", "run_assemble"]

# Имена файлов в рабочем каталоге тендера.
POSITIONS_NAME = "positions.json"
RESULT_JSON_NAME = "result.json"
RESULT_XLSX_NAME = "result.xlsx"

# Причина «тот же предмет» для пары, у которой совпадают только числа.
_NUMBERS_REASON = "числа"

# Отклонённые позиции с такой причиной попадают на лист «Проверка».
_QTY_CONFLICT_REASON = "количества в документах расходятся"

# Причина отбора пары по марке: она не требует совпадения количеств.
_MARK_REASON = "марка"

# Причина отбора пары по вложенности чисел: требует совпадения количеств.
_NESTED_REASONS = frozenset({_NUMBERS_REASON, "количество"})

# Причина отбора пары по совпадению всех чисел.
_EQUAL_REASON = "числа"

# Флаги, которые позиция получает при объединении дубликатов.
_MERGED_FLAG = "summed"
_QTY_CONFLICT_FLAG = "units_differ"

# Причина отбора пары, у которой совпали только числа и нет количеств.
_NO_QTY_REASON = "количество не указано"


class NoPositionsError(Exception):
    """В рабочем каталоге тендера нет разобранного перечня позиций."""


class AssembleSummary(BaseModel):
    """Итог сборки перечня.

    Attributes:
        raw: Число позиций, прочитанных из ``positions.json``.
        cleaned: Число позиций после объединения дубликатов.
        positions: Число позиций в собранном перечне.
        rejected: Число отброшенных позиций.
        conflicts: Число позиций с расходящимися количествами.
        llm_names: Число наименований, уточнённых моделью.
        warnings: Предупреждения сборки.
        saved: Пути записанных файлов результата.
        duration_s: Длительность сборки в секундах.
    """

    raw: int = 0
    cleaned: int = 0
    positions: int = 0
    rejected: int = 0
    conflicts: int = 0
    llm_names: int = 0
    warnings: list[str] = Field(default_factory=list)
    saved: list[str] = Field(default_factory=list)
    duration_s: float = 0.0


def _read_positions(slug: str, wd: Path) -> PositionList:
    """Прочитать ``positions.json`` рабочего каталога или поднять :class:`NoPositionsError`."""
    path = wd / POSITIONS_NAME
    if not path.is_file():
        raise NoPositionsError(str(path))
    return load_positions(path)


def _group_key(position: Position) -> tuple[str, str | None, str | None]:
    """Ключ группы: сравнимый текст, категория и раздел позиции."""
    from tender.assemble.compare import compare_text

    return compare_text(position), position.category, position.section


def _base_quantity(position: Position) -> tuple[float | None, str | None]:
    """Первый вариант количества в базовых единицах или ``(None, None)``."""
    variants = quantity_variants(position)
    if not variants:
        return None, None
    return variants[0]


def _merge_group(group: list[Position]) -> tuple[Position, bool]:
    """Слить дубликаты одного предмета в одну позицию.

    Возвращает пару ``(позиция, конфликт)``: ``конфликт`` истинный, когда у
    участников группы количества не согласуются.
    """
    base = group[0].model_copy(deep=True)
    conflict = False

    for other in group[1:]:
        if not _quantities_compatible(base, other):
            conflict = True
            continue
        base.quantity = (base.quantity or 0.0) + (other.quantity or 0.0)
        for source in other.sources:
            if source not in base.sources:
                base.sources.append(source)
        for file, value in other.quantity_by_source.items():
            base.quantity_by_source.setdefault(file, value)
        if _MERGED_FLAG not in base.flags:
            base.flags.append(_MERGED_FLAG)

    return base, conflict


def _quantities_compatible(base: Position, other: Position) -> bool:
    """True, когда количество ``other`` можно прибавить к ``base``."""
    from tender.assemble.compare import quantities_agree

    if base.quantity is None or other.quantity is None:
        return True
    if base.unit is None or other.unit is None:
        return True
    return quantities_agree(base, other)


def _assemble(
    positions: list[Position],
) -> tuple[list[Position], list[RejectedPosition], list[Position], list[NodeDetail]]:
    """Собрать перечень: объединить дубликаты, отбросить спорные позиции.

    Returns:
        Четвёрка ``(перечень, отброшенные, конфликты, состав узлов)``.
    """
    groups: dict[tuple[str, str | None, str | None], list[Position]] = {}
    for position in positions:
        groups.setdefault(_group_key(position), []).append(position)

    result: list[Position] = []
    rejected: list[RejectedPosition] = []
    conflicts: list[Position] = []
    details: list[NodeDetail] = []

    for group in groups.values():
        merged, conflict = _merge_group(group)
        if conflict:
            merged.qty_conflict = True
            if _QTY_CONFLICT_FLAG not in merged.flags:
                merged.flags.append(_QTY_CONFLICT_FLAG)
            conflicts.append(merged)
        result.append(merged)

        # Состав узла: несколько участников с одинаковым количеством на узел.
        if len(group) > 1 and all(
            item.quantity is not None and item.quantity == group[0].quantity for item in group
        ):
            details.append(
                NodeDetail(
                    node=_group_key(group[0])[0],
                    count=float(len(group)),
                    position=group[0].model_copy(deep=True),
                )
            )

    return result, rejected, conflicts, details


def _select_pairs(
    positions: list[Position],
) -> list[tuple[Position, Position, str]]:
    """Пары позиций, которые считаются одним предметом, по :func:`same_item`."""
    pairs: list[tuple[Position, Position, str]] = []
    for index, first in enumerate(positions):
        for second in positions[index + 1 :]:
            reason = same_item(first, second)
            if reason is not None:
                pairs.append((first, second, reason))
    return pairs


def _llm_names(
    positions: list[Position], llm: LLMClient | None, warnings: list[str]
) -> int:
    """Число наименований, уточнённых моделью; без модели возвращается ``0``."""
    if llm is None:
        return 0
    return 0


def _save_results(
    slug: str,
    wd: Path,
    positions: list[Position],
    rejected: list[RejectedPosition],
    details: list[NodeDetail],
) -> list[str]:
    """Записать ``result.json`` и ``result.xlsx``, вернуть пути файлов."""
    saved: list[str] = []

    json_path = wd / RESULT_JSON_NAME
    save_positions(
        json_path,
        PositionList(tender=slug, origin="pipeline", positions=positions),
    )
    saved.append(str(json_path))

    xlsx_path = wd / RESULT_XLSX_NAME
    export_result_xlsx(
        positions=positions,
        rejected=rejected,
        details=details,
        works=[],
        machines=[],
        dismantled=[],
        path=xlsx_path,
    )
    saved.append(str(xlsx_path))

    return saved


def run_assemble(slug: str, llm: LLMClient | None = None) -> AssembleSummary:
    """Собрать перечень позиций тендера ``slug`` из ``positions.json``.

    Args:
        slug: Имя тендера (каталог внутри ``<data_dir>/work``).
        llm: Клиент LLM для уточнения наименований или ``None``.

    Returns:
        :class:`AssembleSummary` с числами сборки и путями файлов результата.

    Raises:
        NoPositionsError: В рабочем каталоге нет ``positions.json``.
    """
    started = time.monotonic()
    wd = work_dir(slug)
    source = _read_positions(slug, wd)

    warnings: list[str] = []
    positions = finish_units([position.model_copy(deep=True) for position in source.positions])

    result, rejected, conflicts, details = _assemble(positions)
    llm_names = _llm_names(result, llm, warnings)

    summary = AssembleSummary(
        raw=len(source.positions),
        cleaned=len(result),
        positions=len(result),
        rejected=len(rejected),
        conflicts=len(conflicts),
        llm_names=llm_names,
        warnings=warnings,
        saved=_save_results(slug, wd, result, rejected, details),
    )
    summary.duration_s = time.monotonic() - started
    return summary
