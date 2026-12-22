"""Сборка перечня оборудования и материалов из результатов разбора документов.

Модуль читает файлы, записанные ``run_extract`` из рабочей папки тендера,
прогоняет их через конвейер сборки (очистка → узлы → суммирование → слияние →
единицы измерения → классификация) и записывает итоговые файлы. Все данные
готовятся до записи, а сами файлы пишутся через временный файл и ``os.replace``,
поэтому сбой не оставляет частичного ``result.xlsx``.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from tender.assemble.classify import classify_positions
from tender.assemble.cleanup import clean_positions
from tender.assemble.merge import (
    build_positions,
    link_by_code,
    merge_documents,
    sum_within,
)
from tender.assemble.nodes import apply_nodes
from tender.assemble.units import finish_units
from tender.config import work_dir
from tender.extract.base import MachineItem, WorkItem
from tender.export.result_xlsx import export_result_xlsx
from tender.schema import Position, PositionList, load_positions, save_positions

__all__ = ["AssembleSummary", "run_assemble"]

#: Имя файла с разобранными позициями в рабочей папке тендера.
POSITIONS_FILE = "positions.json"

#: Имена необязательных файлов рядом с ``positions.json``.
WORKS_FILE = "works.json"
MACHINES_FILE = "machines.json"
DISMANTLED_FILE = "dismantled.json"

#: Имена итоговых файлов.
RESULT_FILE = "result.json"
REJECTED_FILE = "rejected.json"
NODE_DETAILS_FILE = "node_details.json"
RESULT_XLSX_FILE = "result.xlsx"
REPORT_FILE = "assemble_report.md"

#: Записанные файлы в порядке записи (для ``AssembleSummary.saved``).
OUTPUT_FILES = (
    RESULT_FILE,
    REJECTED_FILE,
    NODE_DETAILS_FILE,
    RESULT_XLSX_FILE,
    REPORT_FILE,
)

#: Позиция считается давальческой, если в примечании есть такие слова.
_CUSTOMER_SUPPLIED = re.compile(
    r"(?i)давальч|силами\s+заказчик|(?:предоставля|поставк)[^.;]{0,40}заказчик"
)


class AssembleSummary(BaseModel):
    """Итог сборки перечня: сколько чего получилось и что записано."""

    raw: int = 0
    cleaned: int = 0
    items: int = 0
    positions: int = 0
    rejected: int = 0
    conflicts: int = 0
    llm_names: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    saved: list[str] = Field(default_factory=list)


def _read_json_list(path: Path, model: type[BaseModel]) -> list[Any]:
    """Прочитать список объектов из ``path``; отсутствующий файл — пустой список."""
    if not path.exists():
        return []
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, list):
        raise ValueError(f"{path.name}: ожидался список, получено {type(payload).__name__}")
    return [model.model_validate(item) for item in payload]


def _write_json(path: Path, payload: Any) -> None:
    """Записать JSON в ``path`` атомарно: временный файл и ``os.replace``."""
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    _write_bytes(path, text.encode("utf-8"))


def _write_bytes(path: Path, data: bytes) -> None:
    """Записать байты в ``path`` атомарно: временный файл и ``os.replace``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, tmp_name = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
        os.replace(tmp_name, path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def _mark_customer_supplied(positions: list[Position]) -> int:
    """Отметить давальческие позиции; вернуть число отмеченных."""
    marked = 0
    for position in positions:
        if position.note and _CUSTOMER_SUPPLIED.search(position.note):
            position.customer_supplied = True
            marked += 1
    return marked


def _conflicts(positions: list[Position]) -> list[Position]:
    """Позиции с расхождением количества между источниками."""
    return [position for position in positions if position.qty_conflict]


def _markdown_cell(value: Any) -> str:
    """Значение для ячейки markdown-таблицы: без переносов строк и ``|``."""
    text = "" if value is None else str(value)
    return text.replace("|", "\\|").replace("\r\n", " ").replace("\n", " ").strip()


def _table(rows: list[list[Any]]) -> list[str]:
    """Markdown-таблица: заголовок, разделитель и строки."""
    if not rows:
        return ["_нет данных_", ""]
    head = [_markdown_cell(cell) for cell in rows[0]]
    lines = ["| " + " | ".join(head) + " |", "|" + "|".join([" --- "] * len(head)) + "|"]
    for row in rows[1:]:
        cells = [_markdown_cell(cell) for cell in row]
        cells += [""] * (len(head) - len(cells))
        lines.append("| " + " | ".join(cells[: len(head)]) + " |")
    lines.append("")
    return lines


def _report(
    slug: str,
    summary: AssembleSummary,
    rejected: list[Any],
    conflicts: list[Position],
    llm_names: list[str],
    warnings: list[str],
) -> str:
    """Текст ``assemble_report.md``: шаги, отклонения, конфликты и категории."""
    lines = [
        f"# Сборка перечня: {slug}",
        "",
        "## Шаги сборки",
        "",
        "| Шаг | Позиций |",
        "| --- | --- |",
        f"| Прочитано из {POSITIONS_FILE} | {summary.raw} |",
        f"| После очистки | {summary.cleaned} |",
        f"| Позиций после узлов | {summary.positions} |",
        f"| Позиций после слияния и единиц | {summary.positions} |",
        "",
        f"Отклонено записей: {summary.rejected}. Слияний (items): {summary.items}.",
        f"Конфликтов количества: {summary.conflicts}.",
        "",
        "## Отклонено",
        "",
    ]
    reasons: dict[str, int] = {}
    for item in rejected:
        reason = getattr(item, "reason", "") or "без причины"
        reasons[reason] = reasons.get(reason, 0) + 1
    lines += _table(
        [["Причина", "Записей"]] + [[reason, count] for reason, count in sorted(reasons.items())]
    )
    lines += ["## Конфликты количества", ""]
    lines += _table(
        [["Наименование", "Единица", "Количество", "Источники"]]
        + [
            [
                position.name,
                position.unit,
                position.quantity,
                "; ".join(f"{key}={value}" for key, value in position.quantity_by_source.items()),
            ]
            for position in conflicts
        ]
    )
    lines += ["## Категории, определённые моделью", ""]
    lines += _table(
        [["Наименование", "Категория"]]
        + [[name, ""] for name in llm_names]
    )
    lines += ["## Предупреждения", ""]
    if warnings:
        lines += [f"- {warning}" for warning in warnings]
    else:
        lines.append("_нет предупреждений_")
    lines.append("")
    return "\n".join(lines)


def run_assemble(slug: str, llm: Any = None) -> AssembleSummary:
    """Собрать перечень тендера ``slug`` из файлов разбора.

    Args:
        slug: Имя тендера — папка в ``<data_dir>/work``.
        llm: Клиент LLM для определения категорий; ``None`` — не обращаться.

    Returns:
        :class:`AssembleSummary` с числами по шагам и списком записанных файлов.

    Raises:
        FileNotFoundError: Нет ``positions.json`` — сначала нужен ``tender extract``.
    """
    folder = work_dir(slug)
    positions_path = folder / POSITIONS_FILE
    if not positions_path.exists():
        raise FileNotFoundError(
            f"нет позиций, сначала выполните tender extract --tender {slug}"
        )

    warnings: list[str] = []
    source = load_positions(positions_path)
    tender = source.tender or slug
    raw = list(source.positions)
    works = _read_json_list(folder / WORKS_FILE, WorkItem)
    machines = _read_json_list(folder / MACHINES_FILE, MachineItem)
    dismantled = _read_json_list(folder / DISMANTLED_FILE, Position)

    cleaned, rejected = clean_positions(raw)
    cleaned, rejected, details = apply_nodes(cleaned)
    links = link_by_code(cleaned)
    items = sum_within(cleaned, links)
    items = merge_documents(items)

    positions: list[Position] = []
    for item in items:
        positions.extend(build_positions(item))

    positions = finish_units(positions)
    _mark_customer_supplied(positions)
    llm_names = classify_positions(positions, llm=llm, warnings=warnings)

    conflicts = _conflicts(positions)
    result = PositionList(tender=tender, origin="pipeline", positions=positions)
    summary = AssembleSummary(
        raw=len(raw),
        cleaned=len(cleaned),
        items=len(items),
        positions=len(positions),
        rejected=len(rejected),
        conflicts=len(conflicts),
        llm_names=list(llm_names),
        warnings=list(warnings),
    )

    report = _report(slug, summary, rejected, conflicts, summary.llm_names, warnings)
    xlsx_path = folder / RESULT_XLSX_FILE
    export_result_xlsx(
        positions, rejected, details, works, machines, dismantled, xlsx_path
    )

    _write_json(folder / RESULT_FILE, result.model_dump(mode="json"))
    _write_json(folder / REJECTED_FILE, [item.model_dump(mode="json") for item in rejected])
    _write_json(folder / NODE_DETAILS_FILE, [item.model_dump(mode="json") for item in details])
    _write_bytes(folder / REPORT_FILE, report.encode("utf-8"))

    summary.saved = [name for name in OUTPUT_FILES if (folder / name).exists()]
    return summary
