"""Конвейер сборки: чистка → узлы → сложение → объединение → единицы → отчёт."""

from __future__ import annotations

import re
import time
from pathlib import Path

from pydantic import BaseModel, Field

from tender.assemble.classify import classify_positions
from tender.assemble.cleanup import clean_positions
from tender.assemble.merge import build_positions, link_by_code, merge_documents, sum_within
from tender.assemble.nodes import apply_nodes
from tender.assemble.report import assemble_report
from tender.assemble.store import read_json_list, write_outputs
from tender.assemble.units import finish_units
from tender.config import work_dir
from tender.extract.base import MachineItem, WorkItem
from tender.schema import Position, load_positions

__all__ = ["AssembleSummary", "NoPositionsError", "run_assemble"]


class NoPositionsError(FileNotFoundError):
    """В каталоге тендера нет ``positions.json``: разбор ещё не выполнялся."""


class AssembleSummary(BaseModel):
    """Итоги сборки: сколько позиций осталось на каждом шаге и что сохранено."""

    raw: int = 0
    cleaned: int = 0
    after_nodes: int = 0
    summed: int = 0
    items: int = 0
    positions: int = 0
    rejected: int = 0
    conflicts: int = 0
    llm_names: int = 0
    warnings: list[str] = Field(default_factory=list)
    saved: list[str] = Field(default_factory=list)
    duration_s: float = 0.0


#: Примечания о поставке/разборке силами заказчика.
CUSTOMER_RE = re.compile(r"(?i)давальч|силами\s+заказчик|(?:предоставля|поставк)[^.;]{0,40}заказчик")


def run_assemble(slug: str, llm=None) -> AssembleSummary:
    """Собрать позиции тендера ``slug`` из ``positions.json`` и записать результаты."""
    start = time.monotonic()
    wd = work_dir(slug)
    from tender.safe_store import PENDING, check_ready
    check_ready(wd)
    marker = wd / PENDING
    expected = {PENDING: marker.read_bytes() if marker.exists() else None}
    path = wd / "positions.json"
    if not path.is_file():
        raise NoPositionsError(f"нет позиций, сначала выполните tender extract --tender {slug}")

    source = load_positions(path).positions
    from tender.assemble.numbered import partition, restore
    from tender.assemble.drawing import attach, is_grid
    drawings = [p for p in source if is_grid(p)]
    ordinary, blocks = partition([p for p in source if not is_grid(p)])
    cleaned, rejected_cleanup = clean_positions([p.model_copy(deep=True) for p in ordinary])
    after_nodes, rejected_nodes, details = apply_nodes(cleaned)
    rejected = [*rejected_cleanup, *rejected_nodes]

    summed = sum_within(after_nodes, link_by_code(after_nodes))
    items = merge_documents(summed)
    result = [pos for item in items for pos in build_positions(item)]
    result = finish_units(restore(result, blocks))

    for pos in result:
        note = getattr(pos, "note", None) or ""
        if CUSTOMER_RE.search(note):
            pos.customer_supplied = True

    warnings: list[str] = []
    from tender.safe_store import DRAWING_REVIEWS
    register = wd / DRAWING_REVIEWS
    expected[DRAWING_REVIEWS] = register.read_bytes() if register.exists() else None
    if drawings or register.exists():
        attach(result, drawings, warnings, register)
    names = classify_positions(result, llm=llm, warnings=warnings)
    conflicts = [p for p in result if getattr(p, "qty_conflict", False)]
    llm_positions = [p for p in result if "category_llm" in (getattr(p, "flags", None) or [])]

    steps = [
        ("Прочитано", len(source)),
        ("Отдельно из нумерованных групп", sum(map(len, blocks))),
        ("После чистки", len(cleaned)),
        ("После узлов", len(after_nodes)),
        ("После сложения", len(summed)),
        ("После объединения документов", len(items)),
        ("Позиций в результате", len(result)),
    ]
    report = assemble_report(slug, steps, rejected, conflicts, llm_positions, warnings)

    works = read_json_list(wd / "works.json", WorkItem)
    machines = read_json_list(wd / "machines.json", MachineItem)
    dismantled = read_json_list(wd / "dismantled.json", Position)
    saved = write_outputs(wd, slug, result, rejected, details, works, machines, dismantled, report, expected=expected)

    return AssembleSummary(
        raw=len(source),
        cleaned=len(cleaned),
        after_nodes=len(after_nodes),
        summed=len(summed),
        items=len(items),
        positions=len(result),
        rejected=len(rejected),
        conflicts=len(conflicts),
        llm_names=len(names),
        warnings=warnings,
        saved=list(saved),
        duration_s=time.monotonic() - start,
    )
