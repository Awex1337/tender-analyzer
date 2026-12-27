"""Точные результаты штатной сверки. Используются только в контрольных прогонах."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from pathlib import Path

from tender.evaluate import (EvalReport, EvaluationTrace, _known_quantities, _quantities_agree,
                             _same_supply)
from tender.full_list import full_positions, load_full_rows
from tender.normalize import norm_unit
from tender.schema import Position, PositionList, is_supply, load_positions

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


def check_part(part, kind, gold, work, report, digest, *, recorded=None):
    """Проверить уже выбранные пары по исходным индексам, без поиска совпадений."""
    error = "Сохранённые пары не соответствуют входам или отчёту сверки."
    if kind == "full":
        full = load_full_rows(work)
        originals = [row.position for row in full]
        evaluated = full_positions(full)
    else:
        originals = evaluated = load_positions(work / "result.json").positions
    available = {i for i, p in enumerate(evaluated) if is_supply(p)}
    if recorded is not None:
        positions, trace = recorded
        require(positions == originals and trace.pred_indices == sorted(available), error)
    rows, extras = part["rows"], part["extras"]
    require(len(rows) == len(gold), error)
    missed = []
    mismatches = []
    words = []
    evidence = 0
    for i, (row, ref) in enumerate(zip(rows, gold, strict=True)):
        require(type(row["gold_index"]) is int and row["gold_index"] == i
                and row["id"] == f"{digest}:{i}" and row["gold"] == ref.model_dump(mode="json"), error)
        pair = row["match"]
        if pair is None:
            missed.append(row["gold"])
            continue
        j = pair["pred_index"]
        require(type(j) is int and j in available and type(pair["gold_index"]) is int
                and pair["gold_index"] == i and pair["position"] == originals[j].model_dump(mode="json"), error)
        available.remove(j)
        pred = evaluated[j]
        unit = None if ref.unit is None else pred.unit is not None and norm_unit(ref.unit) == norm_unit(pred.unit)
        category = None if ref.category is None else ref.category == pred.category
        quantity = _same_supply(ref, pred) or _quantities_agree(ref.quantity, pred.quantity)
        if not quantity:
            mismatches.append(dict(gold=row["gold"], pred=pred.model_dump(mode="json"), score=pair["score"]))
            if ref.quantity is None or not any(q is not None for q, _ in _known_quantities(pred)):
                quantity = None
        require(pair["quantity"] is quantity and pair["category"] is category and pair["unit"] is unit
                and pair["evaluated_unit"] == pred.unit and pair["evaluated_category"] == pred.category
                and pair["method"] in ("name", "words", "evidence"), error)
        if pair["method"] == "words":
            words.append(dict(gold=row["gold"], pred=pred.model_dump(mode="json")))
        evidence += pair["method"] == "evidence"

    indices = sorted(available)
    require(all(type(item["pred_index"]) is int for item in extras)
            and extras == [dict(pred_index=i, position=originals[i].model_dump(mode="json")) for i in indices]
            and report["extras"] == [evaluated[i].model_dump(mode="json") for i in indices]
            and report["missed"] == missed and report["matched_by_quantity"] == evidence, error)

    # Отчёт хранит пары в порядке выбора, подробности — в порядке эталона.
    def ordered(items):
        return sorted(json.dumps(item, sort_keys=True) for item in items)

    require(ordered(mismatches) == ordered(report["quantity_mismatches"])
            and ordered(words) == ordered(report["word_pairs"]), error)
    values = counts(rows, extras)
    require(all(type(n) is int for n in part["counts"].values())
            and values == part["counts"] and values["gold"] == report["gold_count"]
            and values["pred"] == report["pred_count"] and values["matched"] == report["matched"]
            and values["extra"] == report["extra"], error)
    for field, (num, den) in zip(("recall", "precision", "quantity_accuracy", "unit_accuracy",
                                 "category_accuracy", "unit_coverage", "category_coverage"),
                                RATIOS.values(), strict=True):
        require(report[field] == (values[num] / values[den] if values[den] else 0), error)


def fingerprint(data: Path, expected=None) -> str:
    """Защита от порчи после аудита. Входы и кэш проверяются отдельно."""
    paths = [data / "bench.csv"]
    for name in ("bench", "work", "quality"):
        paths.extend(_tree(checked(data / name)))
    manifest = _hashes(data, paths)
    if expected is not None:
        require(all(manifest.get(key, {}).get("sha256") == digest for key, digest in expected.items()),
                "После сверки изменились входы или результаты измерения.")
    return hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()


class Recorder:
    def __init__(self, data: Path, files: dict):
        self.data = data
        self.files = files
        self.expected = {}
        self.packages = {kind: {} for kind in LISTS}

    def _write(self, relative: str, payload: dict):
        content = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode()
        self.expected[f"quality/{relative}"] = hashlib.sha256(content).hexdigest()
        with directory(self.data) as root, _new(root, Path("quality") / relative) as stream:
            stream.write(content)

    def record(self, name, kind, gold, originals, trace, report):
        digest = self.files[f"gold/{name}.json"]["sha256"]
        result = detail(gold, originals, trace, report, digest)
        work = self.data / "work" / name
        # Фиксируем входы до повторного чтения. Итоговый манифест обязан
        # содержать эти же байты, включая оба снимка результата сверки.
        if kind == "assembled":
            sources = ("result.json", "positions.json", "rejected.json", "node_details.json", "leftovers.json")
            for key, info in _hashes(self.data, [work / file for file in sources]).items():
                self.expected[key] = info["sha256"]
            self.expected[f"work/{name}/edits.json"] = None
        check_part(result, kind, gold.positions, work, report.model_dump(mode="json"), digest,
                   recorded=(originals, trace))
        self._write(f"{kind}/{name}.json", result)
        self.packages[kind][name] = result["counts"]

    def finish(self, names: list[str]) -> dict:
        require(all(list(items) == names for items in self.packages.values()), "Не все пары сохранены.")
        total = {kind: totals(list(items.values())) for kind, items in self.packages.items()}
        self._write("totals.json", dict(method=METHOD, totals=total, adjusted_recall=None))
        return dict(method=METHOD, sha256=fingerprint(self.data, self.expected))
