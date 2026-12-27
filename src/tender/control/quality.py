"""Допуск к сравнению. Только чтение серии, без запуска обработки и модели."""

from dataclasses import dataclass
from pathlib import Path

from .files import cache_files, check_inputs, read, require, run_path, verified_gold
from .measurement import LISTS, METHOD, counts, fingerprint, totals
from .runner import summary


@dataclass
class Run:
    protocol: dict
    data: Path
    total: dict

    def package(self, name: str) -> dict:
        key = f"gold/{name}.json"
        meta = self.protocol["files"][key]
        gold = verified_gold(self.data / key, meta).positions
        regular = read(self.data / "bench" / self.protocol["bench_date"] / f"{name}.json")
        require(all(regular[k]["gold_count"] == len(gold) for k in (*LISTS, "raw")),
                "Нет полного отчёта bench.")
        result = {}
        for kind in LISTS:
            part = read(self.data / "quality" / kind / f"{name}.json")
            rows, extras = part["rows"], part["extras"]
            indices = [p["pred_index"] for p in extras]
            for i, (row, position) in enumerate(zip(rows, gold, strict=True)):
                require(row["id"] == f"{meta['sha256']}:{i}" and row["gold_index"] == i
                        and row["gold"] == position.model_dump(mode="json"), "Повреждён эталон в отчёте.")
                if match := row["match"]:
                    require(match["gold_index"] == i, "Нарушены индексы пар.")
                    indices.append(match["pred_index"])
            values = counts(rows, extras)
            require(len(set(indices)) == len(indices) and values == part["counts"]
                    and values["matched"] == regular[kind]["matched"]
                    and values["pred"] == regular[kind]["pred_count"]
                    and values["quantity_mismatches"] == len(regular[kind]["quantity_mismatches"]),
                    "Не согласуются показатели и строки.")
            part["counts"] = values
            result[kind] = part
        return result


def load_run(folder: Path, run_id: str, kit: dict) -> Run:
    report = summary(folder, run_id)
    require(report["status"] in ("успех", "проверить"), "Нужен завершённый прогон без ошибок.")
    require(report["names"] == kit["names"] and report["files"] == kit["files"],
            "Не совпал контрольный комплект.")
    measurement = report.get("measurement")
    require(measurement and measurement["method"] == METHOD,
            "Нужен новый замер с совместимой методикой и сохранёнными парами.")
    data = run_path(folder, run_id) / "data"
    check_inputs(data, kit["files"])
    require(cache_files(data) == report["cache"], "Кэш прогона повреждён.")
    require(fingerprint(data) == measurement["sha256"], "Изменились результаты или журналы.")
    saved = read(data / "quality/totals.json")
    require(saved["method"] == METHOD, "Не совпадает методика.")
    return Run(report, data, saved["totals"])


def checked_totals(packages: list[dict], run: Run) -> dict:
    result = {k: totals([p[k] for p in packages]) for k in LISTS}
    require(result == run.total, "Итоги не согласуются с пакетами.")
    return result


def different_conditions(a: dict, b: dict) -> list[str]:
    fields = {"model": "модель", "ocr": "OCR", "initial_cache": "входной кэш",
              "python": "Python", "uv_lock": "зависимости", "libraries": "библиотеки"}
    changed = [label for key, label in fields.items() if a[key] != b[key]]
    if a["health"]["programs"] != b["health"]["programs"]:
        changed.append("внешние программы")
    if a["cache_from"] != b["cache_from"]:
        changed.append("источник кэша")
    if any(a["cache"][k] != b["cache"][k] for k in a["cache"].keys() & b["cache"].keys()):
        changed.append("разные ответы для одного ключа кэша")
    return changed
