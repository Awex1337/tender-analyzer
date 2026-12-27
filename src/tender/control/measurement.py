"""Точные результаты штатной сверки. Используются только в контрольных прогонах."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from pathlib import Path

from tender.evaluate import EvalReport, EvaluationTrace
from tender.schema import Position, PositionList

from .files import _hashes, _new, _tree, checked, directory, require

# Менять при несовместимом изменении методики или формата фактических пар.
METHOD = 1
LISTS = ("assembled", "full")
RATIOS = {
    "полнота": ("matched", "gold"),
    "точность": ("matched", "pred"),
    "количества": ("quantity_ok", "gold"),
    "единицы": ("unit_ok", "unit_comparable"),
    "категории": ("category_ok", "category_comparable"),
    "заполнено единиц": ("unit_filled", "unit_comparable"),
    "заполнено категорий": ("category_filled", "category_comparable"),
}


def counts(rows: list[dict], extras: list[dict]) -> dict:
    matches = [row["match"] for row in rows if row["match"] is not None]
    result = dict(gold=len(rows), pred=len(matches) + len(extras), matched=len(matches),
                  missed=len(rows) - len(matches), extra=len(extras),
                  quantity_ok=sum(p["quantity"] is True for p in matches),
                  quantity_wrong=sum(p["quantity"] is False for p in matches),
                  quantity_unknown=sum(p["quantity"] is None for p in matches))
    # В EvalReport.quantity_mismatches входят также пары без данных.
    result["quantity_mismatches"] = len(matches) - result["quantity_ok"]
    for key in ("unit", "category"):
        comparable = [p for p in matches if p[key] is not None]
        result[key + "_comparable"] = len(comparable)
        result[key + "_ok"] = sum(p[key] is True for p in comparable)
        result[key + "_filled"] = sum(p["evaluated_" + key] is not None for p in comparable)
    return result


def totals(packages: list[dict]) -> dict:
    return {key: sum(package[key] for package in packages) for key in packages[0]}


def detail(gold: PositionList, originals: list[Position], trace: EvaluationTrace,
           report: EvalReport, digest: str) -> dict:
    rows = [dict(id=f"{digest}:{i}", gold_index=i, gold=p.model_dump(mode="json"), match=None)
            for i, p in enumerate(gold.positions)]
    taken = set()
    for pair in trace.pairs:
        pred = originals[pair.pred_index].model_dump(mode="json")
        rows[pair.gold_index]["match"] = dict(**asdict(pair), position=pred)
        taken.add(pair.pred_index)
    extras = [dict(pred_index=i, position=originals[i].model_dump(mode="json"))
              for i in trace.pred_indices if i not in taken]
    values = counts(rows, extras)
    require((values["gold"], values["pred"], values["matched"], values["extra"],
             values["quantity_mismatches"]) == (report.gold_count, report.pred_count, report.matched,
                                               report.extra, len(report.quantity_mismatches)),
            "Не согласуются пары и отчёт сверки.")
    return dict(rows=rows, extras=extras, counts=values)


def fingerprint(data: Path) -> str:
    """Защита от порчи после аудита. Входы и кэш проверяются отдельно."""
    paths = [data / "bench.csv"]
    for name in ("bench", "work", "quality"):
        paths.extend(_tree(checked(data / name)))
    manifest = _hashes(data, paths)
    return hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()


class Recorder:
    def __init__(self, data: Path, files: dict):
        self.data = data
        self.files = files
        self.packages = {kind: {} for kind in LISTS}

    def _write(self, relative: str, payload: dict):
        with directory(self.data) as root, _new(root, Path("quality") / relative) as stream:
            stream.write(json.dumps(payload, ensure_ascii=False, allow_nan=False).encode())

    def record(self, name, kind, gold, originals, trace, report):
        digest = self.files[f"gold/{name}.json"]["sha256"]
        result = detail(gold, originals, trace, report, digest)
        self._write(f"{kind}/{name}.json", result)
        self.packages[kind][name] = result["counts"]

    def finish(self, names: list[str]) -> dict:
        require(all(list(items) == names for items in self.packages.values()), "Не все пары сохранены.")
        total = {kind: totals(list(items.values())) for kind, items in self.packages.items()}
        self._write("totals.json", dict(method=METHOD, totals=total, adjusted_recall=None))
        return dict(method=METHOD, sha256=fingerprint(self.data))
