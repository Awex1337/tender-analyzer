"""Прогон разбора всего пакета тендера по описи документов.

Модуль читает ``inventory.json`` рабочего каталога тендера, разбирает каждый
релевантный документ (:mod:`tender.extract.vor_xlsx` и
:mod:`tender.extract.docx_tables`), дорабатывает «трудные» ячейки через LLM,
объединяет дубликаты внутри одного документа и сохраняет результаты:
``positions.json``, ``works.json``, ``positions.xlsx`` и ``unparsed.md``.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from tender.config import work_dir
from tender.extract.base import ExtractResult, HardCell, MachineItem, WorkItem
from tender.extract.docx_tables import extract as extract_docx
from tender.extract.llm_cells import extract_hard_cells, write_unparsed
from tender.extract.vor_xlsx import extract as extract_vor
from tender.export.mat_xlsx import export_mat_xlsx
from tender.ingest.inventory import DocType, Inventory, load_inventory
from tender.normalize import norm_text
from tender.schema import Position, PositionList, save_positions

if TYPE_CHECKING:  # pragma: no cover - только для подсказок типов
    from tender.llm.client import LLMClient

__all__ = ["ExtractSummary", "NoInventoryError", "run_extract"]

# Имена файлов результатов в рабочем каталоге тендера.
INVENTORY_NAME = "inventory.json"
POSITIONS_NAME = "positions.json"
WORKS_NAME = "works.json"
MACHINES_NAME = "machines.json"
POSITIONS_XLSX_NAME = "positions.xlsx"
UNPARSED_NAME = "unparsed.md"

# Расширения, разбираемые для каждого типа документа.
_VOR_EXTS = frozenset({".xlsx", ".xlsm"})
_DOCX_EXTS = frozenset({".docx"})

# Строка отчёта о документе, который в фазе 3 не разбирается.
_UNSUPPORTED = "не поддерживается в фазе 3"


class NoInventoryError(Exception):
    """В рабочем каталоге тендера нет описи документов."""


class ExtractSummary(BaseModel):
    """Итог прогона разбора пакета тендера.

    Attributes:
        per_doc: Число позиций, найденных в каждом документе.
        report: Строки человекочитаемого отчёта.
        warnings: Предупреждения всех документов и разбора ячеек.
        positions: Число позиций в итоговом перечне.
        works: Число работ ведомости объёмов работ.
        machines: Число строк таблиц машин и механизмов.
        hard_cells: Число «трудных» ячеек, пришедших из документов.
        unparsed: Число ячеек, которые не разобрал ни правилами разбора, ни LLM.
        llm_calls: Число запросов к модели.
        duration_s: Длительность прогона в секундах.
        saved: Пути записанных файлов результатов.
    """

    per_doc: dict[str, int] = Field(default_factory=dict)
    report: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    positions: int = 0
    works: int = 0
    machines: int = 0
    hard_cells: int = 0
    unparsed: int = 0
    llm_calls: int = 0
    duration_s: float = 0.0
    saved: list[str] = Field(default_factory=list)


def _suffix(doc_path: str) -> str:
    """Расширение пути документа в нижнем регистре, всегда с точкой."""
    suffix = Path(doc_path).suffix.lower()
    return suffix if suffix.startswith(".") else f".{suffix}" if suffix else ""


def _extractor(doc_type: DocType, ext: str):
    """Функция разбора для типа документа или ``None``, если тип не разбирается."""
    if doc_type is DocType.VOR and ext in _VOR_EXTS:
        return extract_vor
    if doc_type is DocType.TECH_PART and ext in _DOCX_EXTS:
        return extract_docx
    return None


def _merge_key(position: Position) -> tuple[str, str, str]:
    """Ключ объединения дубликатов внутри одного документа."""
    return (
        norm_text(position.name),
        position.mark or "",
        position.unit or "",
    )


def _merge_quantity(left: float | None, right: float | None) -> float | None:
    """Сумма количеств: ``None`` при отсутствии обоих значений."""
    if left is None and right is None:
        return None
    return (left or 0.0) + (right or 0.0)


def _merge_pair(first: Position, second: Position) -> Position:
    """Объединить две одинаковые позиции: количества складываются, источники объединяются."""
    return Position(
        name=first.name,
        mark=first.mark,
        gost=first.gost,
        characteristics=first.characteristics or second.characteristics,
        quantity=_merge_quantity(first.quantity, second.quantity),
        unit=first.unit,
        unit_raw=first.unit_raw,
        category=first.category or second.category,
        group=first.group or second.group,
        section=first.section or second.section,
        customer_supplied=first.customer_supplied or second.customer_supplied,
        note=first.note or second.note,
        sources=[*first.sources, *second.sources],
        confidence=min(
            first.confidence if first.confidence is not None else 1.0,
            second.confidence if second.confidence is not None else 1.0,
        ),
    )


def _dedup(positions: list[Position]) -> list[Position]:
    """Объединить дубликаты позиций одного документа, сохранив порядок первых вхождений."""
    merged: dict[tuple[str, str, str], Position] = {}
    for position in positions:
        key = _merge_key(position)
        existing = merged.get(key)
        merged[key] = position if existing is None else _merge_pair(existing, position)
    return list(merged.values())


def _write_json_list(path: Path, items: list[BaseModel]) -> None:
    """Записать список моделей в JSON-файл ``path`` (тот же стиль, что и у ``works.json``)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            [item.model_dump() for item in items], ensure_ascii=False, indent=2
        )
        + "\n",
        encoding="utf-8",
    )


def _save_results(
    slug: str,
    wd: Path,
    positions: list[Position],
    works: list[WorkItem],
    machines: list[MachineItem],
    unparsed: list[HardCell],
) -> list[str]:
    """Записать результаты прогона и вернуть пути записанных файлов."""
    saved: list[str] = []

    positions_path = wd / POSITIONS_NAME
    save_positions(
        positions_path,
        PositionList(tender=slug, origin="pipeline", positions=positions),
    )
    saved.append(str(positions_path))

    works_path = wd / WORKS_NAME
    _write_json_list(works_path, works)
    saved.append(str(works_path))

    machines_path = wd / MACHINES_NAME
    _write_json_list(machines_path, machines)
    saved.append(str(machines_path))

    xlsx_path = wd / POSITIONS_XLSX_NAME
    export_mat_xlsx(positions, xlsx_path)
    saved.append(str(xlsx_path))

    unparsed_path = wd / UNPARSED_NAME
    if unparsed:
        write_unparsed(unparsed, unparsed_path)
        saved.append(str(unparsed_path))
    elif unparsed_path.exists():
        unparsed_path.unlink()

    return saved


def run_extract(slug: str, llm: LLMClient | None = None, only: str | None = None) -> ExtractSummary:
    """Разобрать все релевантные документы пакета тендера ``slug``.

    Args:
        slug: Имя тендера (каталог внутри ``<data_dir>/work``).
        llm: Клиент LLM для разбора «трудных» ячеек или ``None``.
        only: Путь документа (как в описи), который нужно разобрать; остальные
            пропускаются.

    Returns:
        :class:`ExtractSummary` с перечнем позиций, отчётом и путями файлов.

    Raises:
        NoInventoryError: В рабочем каталоге нет ``inventory.json``.
    """
    started = time.monotonic()
    wd = work_dir(slug)
    inventory_path = wd / INVENTORY_NAME
    if not inventory_path.exists():
        raise NoInventoryError(str(inventory_path))

    inventory: Inventory = load_inventory(inventory_path)
    files_dir = wd / "files"

    summary = ExtractSummary()
    positions: list[Position] = []
    works: list[WorkItem] = []
    machines: list[MachineItem] = []
    unparsed: list[HardCell] = []

    for doc in inventory.documents:
        if only is not None and doc.path != only:
            continue
        if not doc.relevant:
            continue

        ext = _suffix(doc.path)
        extractor = _extractor(doc.doc_type, ext)
        if extractor is None:
            summary.report.append(f"{doc.path}: {_UNSUPPORTED}")
            continue

        try:
            result: ExtractResult = extractor(doc, files_dir / doc.path, llm)
        except Exception as error:  # noqa: BLE001 - ошибка одного документа не роняет прогон
            summary.warnings.append(f"{doc.path}: ошибка извлечения: {error}")
            continue

        summary.warnings.extend(result.warnings)
        summary.hard_cells += len(result.hard_cells)

        cells = extract_hard_cells(result.hard_cells, llm)
        summary.llm_calls += cells.calls
        summary.warnings.extend(cells.warnings)
        unparsed.extend(cells.unparsed)

        doc_positions = _dedup([*result.positions, *cells.positions])
        positions.extend(doc_positions)
        works.extend(result.works)
        machines.extend(result.machines)

        summary.per_doc[doc.path] = len(doc_positions)
        summary.report.append(f"{doc.path}: {len(doc_positions)} позиций")

    summary.positions = len(positions)
    summary.works = len(works)
    summary.machines = len(machines)
    summary.unparsed = len(unparsed)
    summary.saved = _save_results(slug, wd, positions, works, machines, unparsed)
    summary.duration_s = time.monotonic() - started
    return summary
