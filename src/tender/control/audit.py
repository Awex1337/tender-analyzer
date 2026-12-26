"""Сверка завершённых стадий bench с описью, файлами и наблюдениями клиентов."""

from __future__ import annotations

from pathlib import Path

from tender import config
from tender.bench import BenchResult, BenchTender, read_bench_rows
from tender.extract.base import Leftovers
from tender.extract.run import is_supported
from tender.ingest.classify import RULES_VERSION
from tender.ingest.inventory import load_inventory
from tender.ingest.unpack import ARCHIVE_EXTS
from tender.safe_store import ASSEMBLY, EXTRACT, check_ready
from tender.schema import load_positions

from .files import ControlError, read, require

# Эти сбои конвейер пока передаёт только текстом. Остальные предупреждения
# остаются на проверку человеку, в том числе о содержимом таблицы.
_FAILURES = (
    "не удалось прочитать", "не удалось проверить таблицы", "ошибка извлечения:",
    "таблицы не разобраны, проверьте лист", "страница пропущена", "ошибка OCR",
    "LLM недоступен", "LLM не разобрал", "LLM-классификация недоступна", "Модель не ответила",
)


def _outputs(row: BenchTender, report_dir: Path, files: dict, errors: list, warnings: list):
    name = row.tender
    wd = config.work_dir(name)
    inv = load_inventory(wd / "inventory.json")
    require(inv.tender == name and inv.rules_version == RULES_VERSION and inv.documents,
            "Опись пустая, устарела или принадлежит другому пакету.")
    prefix = f"tenders/{name}/raw/"
    by_path = {doc.path: doc.sha256 for doc in inv.documents}
    require(all(by_path.get(path.removeprefix(prefix)) == entry["sha256"]
                for path, entry in files.items() if path.startswith(prefix)),
            "В описи отсутствует исходный документ или изменилось содержимое.")
    warnings.extend(inv.warnings)
    expected = set()
    for doc in inv.documents:
        if doc.ext == ".pdf" and not doc.pages:
            errors.append(f"{doc.path} — не удалось определить страницы PDF.")
        if doc.status != "ok":
            errors.append(f"{doc.path} — сбой преобразования.")
        if doc.relevant and is_supported(doc.doc_type, doc.ext):
            expected.add(doc.path)
        for warning in doc.warnings:
            failed = doc.ext in ARCHIVE_EXTS and not warning.startswith("имя сокращено:")
            (errors if failed else warnings).append(f"{doc.path} — {warning}")

    extract, assembly = row.extraction, row.assembly
    if extract:
        warnings.extend(extract.warnings)
        if set(extract.per_doc) != expected:
            errors.append("Не все участвующие документы прошли извлечение.")
    if assembly:
        warnings.extend(assembly.warnings)
    require(extract is not None and assembly is not None, "Извлечение или сборка не завершены.")
    check_ready(wd, for_export=True)
    for filename in (*EXTRACT, *ASSEMBLY):
        if filename == "unparsed.md" and not extract.unparsed:
            continue
        path = wd / filename
        require(path.is_file() and path.stat().st_size, f"Нет результата стадии — {filename}.")
    for filename, count in (("positions.json", extract.positions),
                            ("result.json", assembly.positions + assembly.works + assembly.machines)):
        positions = load_positions(wd / filename)
        require(positions.tender == name and positions.origin == "pipeline"
                and len(positions.positions) == count, f"Не согласуется со стадией — {filename}.")
    require(assembly.raw == extract.positions, "Сборка получила другой перечень.")
    for sheet in Leftovers.model_validate(read(wd / "leftovers.json")).sheets:
        if sheet.reason == "лист не прочитан":
            errors.append(f"{sheet.file}, стр. {sheet.page} — {sheet.reason}.")
    if not extract.positions:
        warnings.append("Не извлечено ни одной позиции. Проверьте состав пакета.")
    if row.llm_calls or row.cache_hits:
        require((wd / "logs/llm.jsonl").is_file(), "Нет журнала модели.")
    report = read(report_dir / f"{name}.json")
    for key, result in (("assembled", row.report), ("raw", row.raw_report), ("full", row.full_report)):
        require(result is not None and result.gold_count == row.gold > 0
                and report.get(key) == result.model_dump(mode="json"),
                f"Отсутствует или не совпадает раздел сверки {key}.")


def audit(result: BenchResult, names: list[str], files: dict, usage: dict) -> dict:
    errors = []
    if result.failed or [row.tender for row in result.rows] != names:
        errors.append("Сбой пакета либо нарушены состав или порядок обработки.")
    if [row.tender for row in read_bench_rows(result.csv_path)] != names:
        errors.append("Журнал bench.csv неполон.")
    rows = {row.tender: row for row in result.rows}
    packages = []
    for name in names:
        stats = usage.get(name, {})
        problems, warnings = [], []
        row = rows.get(name)
        if not row:
            problems.append("Пакет не обработан.")
        elif row.error:
            stage = "сверка" if row.assembly else "сборка" if row.extraction else "опись или извлечение"
            problems.append(f"Не завершён этап — {stage}.")
            if row.error.startswith("Недостаточно места"):
                problems.append(row.error)
        if stats.get("model") == "ошибка":
            problems.append("Модель перестала отвечать или вернула недопустимый ответ.")
        if stats.get("ocr") == "ошибка":
            problems.append("Ошибка распознавания страницы.")
        if row:
            try:
                _outputs(row, result.report_dir, files, problems, warnings)
            except ControlError as error:
                problems.append(str(error))
            except (OSError, ValueError, AttributeError, TypeError):
                problems.append("Отсутствует или повреждён обязательный файл стадии.")
        for warning in warnings:
            if any(marker in warning for marker in _FAILURES):
                problems.append(warning)
        notes = [warning for warning in warnings if warning not in problems]
        packages.append(dict(name=name, completed=bool(row and row.full_report and not row.error),
                             errors=problems, warnings=notes, **stats))
    return dict(packages=packages, errors=errors, bench_date=result.date)
