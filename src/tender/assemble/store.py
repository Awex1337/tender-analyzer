"""Атомарная запись результатов сборки в рабочую папку тендера."""

from __future__ import annotations

import json
from tempfile import TemporaryDirectory
from tender.safe_store import ASSEMBLY, publish, PENDING
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel

from tender.export.result_xlsx import export_result_xlsx
from tender.leftovers import load_leftovers, sort_leftovers
from tender.schema import NodeDetail, Position, PositionList, RejectedPosition

ModelT = TypeVar("ModelT", bound=BaseModel)

# Имена файлов результатов в рабочей папке.
RESULT_XLSX = "result.xlsx"
RESULT_JSON = "result.json"
REJECTED_JSON = "rejected.json"
NODE_DETAILS_JSON = "node_details.json"
REPORT_MD = "assemble_report.md"

def read_json_list(path: Path, model: type[ModelT]) -> list[ModelT]:
    """Прочитать JSON-список из ``path``; отсутствующий файл даёт пустой список."""
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    return [model.model_validate(item) for item in data]


def _dump_json(payload: Any) -> str:
    """Сериализовать в JSON: кириллица как есть, отступ 2, перевод строки в конце."""
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def write_outputs(
    wd: Path,
    slug: str,
    positions: list[Position],
    rejected: list[RejectedPosition],
    details: list[NodeDetail],
    works: list,
    machines: list,
    dismantled: list[Position],
    report: str,
    *, expected: dict[str, bytes | None] | None = None,
) -> list[str]:
    """Подготовить пять файлов и опубликовать с резервной копией."""
    folder = Path(wd)
    folder.mkdir(parents=True, exist_ok=True)
    left = load_leftovers(folder)
    read = [*positions, *(item.position for item in rejected)]
    view = sort_leftovers(left, read) if left is not None else None
    with TemporaryDirectory(dir=folder) as stage:
        tmp = {name: Path(stage) / name for name in ASSEMBLY}
        export_result_xlsx(
            positions, rejected, details, works, machines, dismantled, tmp[RESULT_XLSX], view
        )

        result_list = PositionList(
            tender=slug, origin="pipeline", positions=positions
        )
        tmp[RESULT_JSON].write_text(
            _dump_json(result_list.model_dump(mode="json")), encoding="utf-8"
        )
        tmp[REJECTED_JSON].write_text(
            _dump_json([item.model_dump(mode="json") for item in rejected]),
            encoding="utf-8",
        )
        tmp[NODE_DETAILS_JSON].write_text(
            _dump_json([item.model_dump(mode="json") for item in details]),
            encoding="utf-8",
        )
        tmp[REPORT_MD].write_text(report, encoding="utf-8")

        publish(folder, {**tmp, PENDING: None}, expected=expected)

    return [str(folder / name) for name in ASSEMBLY]
