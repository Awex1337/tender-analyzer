"""Выгрузка собранного перечня с учётом правок пользователя.

Собранный ``result.json`` никогда не изменяется: правки из ``edits.json``
накладываются на него при выгрузке в Excel, а сам факт правок фиксируется
в ``feedback.jsonl`` для последующего разбора.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from tender.assemble.store import read_json_list
from tender.config import work_dir
from tender.safe_store import check_ready
from tender.edits import final_positions, open_edits
from tender.export.result_xlsx import export_result_xlsx
from tender.extract.base import MachineItem, WorkItem
from tender.leftovers import view_leftovers
from tender.review import first_source, source_place
from tender.schema import NodeDetail, Position, RejectedPosition

__all__ = [
    "STALE_TEXT",
    "FEEDBACK_NAME",
    "build_edited_xlsx",
    "feedback_text",
    "write_feedback",
]

# Сообщение об устаревших правках: их нужно перенести на новую сборку.
STALE_TEXT = "правки относятся к прежней сборке, сначала перенесите их"

# Имя файла с журналом правок внутри каталога работы.
FEEDBACK_NAME = "feedback.jsonl"


def _open(slug: str) -> tuple[list[Position], list[RejectedPosition]]:
    """Итоговые позиции и отклонённые строки каталога ``work_dir(slug)``.

    Устаревшие правки — ошибка: сначала их нужно перенести на новую сборку.
    """
    check_ready(work_dir(slug), for_export=True)
    positions, edits, stale = open_edits(work_dir(slug))
    if stale:
        raise ValueError(STALE_TEXT)
    kept, rejected = final_positions(positions, edits)
    return kept, rejected


def build_edited_xlsx(slug: str) -> bytes:
    """Собрать книгу перечня с учётом правок и вернуть её байты.

    Файлы каталога работы не изменяются: книга пишется во временный каталог.
    """
    positions, rejected = _open(slug)
    work = work_dir(slug)

    rejected = rejected + read_json_list(work / "rejected.json", RejectedPosition)
    details = read_json_list(work / "node_details.json", NodeDetail)
    works = read_json_list(work / "works.json", WorkItem)
    machines = read_json_list(work / "machines.json", MachineItem)
    dismantled = read_json_list(work / "dismantled.json", Position)

    with tempfile.TemporaryDirectory() as tmp:
        path = export_result_xlsx(
            positions,
            rejected,
            details,
            works,
            machines,
            dismantled,
            Path(tmp) / "result.xlsx",
            view_leftovers(work),
        )
        return Path(path).read_bytes()


def _feedback_rows(slug: str) -> list[dict]:
    """Строки журнала правок: изменения, удаления, отметки, добавления и возвраты.

    Строка, которую вписали вручную и сами же удалили, о правилах ничего не говорит,
    поэтому в журнал не попадает.
    """
    check_ready(work_dir(slug), for_export=True)
    _, edits, stale = open_edits(work_dir(slug))
    if stale:
        raise ValueError(STALE_TEXT)

    rows: list[dict] = []
    for row in edits.rows:
        before = row.before
        if row.deleted:
            action, after = "deleted", None
        elif row.after is not None:
            action, after = "changed", row.after
        else:
            action, after = "checked", before
        source = first_source(before if after is None else after)
        rows.append(
            {
                "tender": slug,
                "action": action,
                "before": before.model_dump(mode="json"),
                "after": after.model_dump(mode="json") if after is not None else None,
                "source": source_place(source),
            }
        )

    for added in edits.added:
        if added.deleted:
            continue
        position = added.plain()
        rows.append(
            {
                "tender": slug,
                "action": "added" if added.origin is None else "returned",
                "before": added.origin.model_dump(mode="json") if added.origin else None,
                "after": position.model_dump(mode="json"),
                "source": source_place(first_source(position)),
            }
        )
    return rows


def feedback_text(slug: str) -> str:
    """Журнал правок: по одной записи JSON в строке."""
    return "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in _feedback_rows(slug))


def write_feedback(slug: str) -> Path:
    """Записать журнал правок ``feedback.jsonl`` каталога работы и вернуть путь.

    Файл пишется заново через временный файл и ``os.replace``, поэтому повторный
    вызов не удваивает записи.
    """
    payload = feedback_text(slug)
    target = work_dir(slug) / FEEDBACK_NAME
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(payload, encoding="utf-8")
    os.replace(tmp, target)
    return target
