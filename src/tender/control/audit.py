"""Сверка завершённых стадий bench с описью, файлами и наблюдениями клиентов."""

from __future__ import annotations

import hashlib
import json
import re
import zipfile
import zlib
from pathlib import Path

from tender import config
from tender.bench import BenchResult, BenchTender, read_bench_rows
from tender.extract.base import Leftovers
from tender.extract.run import is_supported
from tender.ingest import unpack
from tender.ingest.classify import RULES_VERSION
from tender.ingest.inventory import load_inventory, sha256_file
from tender.ingest.names import is_service_path, shorten_name
from tender.safe_store import ASSEMBLY, EXTRACT, check_ready
from tender.schema import load_positions

from .files import ControlError, _open, checked, read, require

# Сбои отдельных страниц передаются только текстом. Распознаём начало
# сообщения конвейера, предварительно убрав точный путь документа.
_PAGE_FAILURE = re.compile(
    r"стр\. [0-9]+ — (?:таблицы не разобраны, проверьте лист|разметка страницы недоступна|"
    r"ошибка OCR \(|скан, OCR отключён)"
)


def _archives(root, documents, raw, errors, warnings):
    # Все уровни, в том числе ZIP внутри другого архива, уже перечислены в описи.
    destinations = set(raw)
    for path in documents:
        archive = Path(path)
        if archive.suffix.lower() not in unpack.ARCHIVE_EXTS:
            continue
        if archive.suffix.lower() != ".zip":
            warnings.append(f"{path} — полнота внешней распаковки не подтверждена.")
            continue
        try:
            with zipfile.ZipFile(root / path) as source:
                for entry in source.infolist():
                    name = unpack._entry_name(entry)
                    if (name.endswith("/") or unpack.is_office_temp(name)
                            or is_service_path(name) or unpack.is_unsafe_path(name)):
                        continue
                    short = "/".join(shorten_name(part) for part in name.split("/"))
                    key = str(unpack._target_dir(archive) / short)
                    if key in destinations:
                        errors.append(f"{path} — совпадение путей при распаковке ZIP: {key}.")
                    destinations.add(key)
                    if key not in documents:
                        errors.append(f"{path} — вложение отсутствует в описи: {key}.")
                    elif entry.file_size != (root / key).stat().st_size:
                        errors.append(f"{path} — размер вложения изменился: {key}.")
                    else:
                        with source.open(entry) as stream:
                            digest = hashlib.file_digest(stream, "sha256").hexdigest()
                        if digest != documents[key]:
                            errors.append(f"{path} — SHA-256 вложения не совпадает с описью: {key}.")
        except (OSError, ValueError, RuntimeError, EOFError, zlib.error, zipfile.BadZipFile):
            errors.append(f"{path} — не удалось проверить состав ZIP.")
    return destinations


def _conversions(documents, originals, errors):
    """Каждый результат должен быть новым файлом с одним взаимным указанием источника."""
    records = {doc.path: doc for doc in documents}
    outputs = set()
    for doc in documents:
        target = doc.converted_to
        if target is not None:
            if target in originals or target in outputs:
                errors.append(f"{target} — перезапись при конвертации.")
            outputs.add(target)
            if target not in records or records[target].converted_from != doc.path:
                errors.append(f"{doc.path} — не подтверждена обратная связь конвертации.")
        source = doc.converted_from
        if source is not None and (source not in records or records[source].converted_to != doc.path):
            errors.append(f"{doc.path} — не подтверждён источник конвертации.")


def _outputs(row: BenchTender, report_dir: Path, files: dict, errors: list, warnings: list,
             empty: set, opened: dict, expected_hashes: dict):
    name = row.tender
    wd = config.work_dir(name)
    inv = load_inventory(wd / "inventory.json")
    require(inv.tender == name and inv.rules_version == RULES_VERSION and inv.documents,
            "Опись пустая, устарела или принадлежит другому пакету.")
    prefix = f"tenders/{name}/raw/"
    by_path = {doc.path: doc.sha256 for doc in inv.documents}
    for path, digest in by_path.items():
        document = checked(wd / "files" / path)
        if (not document.is_relative_to(wd / "files") or not document.is_file()
                or sha256_file(document) != digest
                or (path in opened and document.stat().st_ctime_ns != opened[path])):
            errors.append(f"{path} — входной документ изменился после составления описи.")
    raw = {key.removeprefix(prefix): entry["sha256"] for key, entry in files.items()
           if key.startswith(prefix)}
    originals = _archives(wd / "files", by_path, raw, errors, warnings)
    _conversions(inv.documents, originals, errors)
    require(all(by_path.get(path) == digest for path, digest in raw.items()),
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
            failed = (doc.ext in unpack.ARCHIVE_EXTS
                      and not warning.startswith("имя сокращено:")
                      and not (doc.ext in (".rar", ".7z") and warning.startswith(unpack.EXTERNAL_SUCCESS))
                      or warning.startswith(("не удалось прочитать:", "не удалось прочитать PDF:",
                                             "не удалось проверить таблицы:"))
                      or _PAGE_FAILURE.match(warning))
            (errors if failed else warnings).append(f"{doc.path} — {warning}")

    extract, assembly = row.extraction, row.assembly
    if extract:
        for warning in extract.warnings:
            message = warning
            if "стр." in warning:
                for path in by_path:
                    if warning.startswith(path + ": "):
                        message = warning[len(path) + 2:]
                        break
            (errors if _PAGE_FAILURE.match(message) else warnings).append(warning)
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
        if sheet.reason == "лист не прочитан" and (sheet.file, sheet.page) not in empty:
            errors.append(f"{sheet.file}, стр. {sheet.page} — {sheet.reason}.")
    if not extract.positions:
        warnings.append("Не извлечено ни одной позиции. Проверьте состав пакета.")
    if row.llm_calls or row.cache_hits:
        require((wd / "logs/llm.jsonl").is_file(), "Нет журнала модели.")
    path = report_dir / f"{name}.json"
    with _open(path) as stream:
        content = stream.read()
    report = json.loads(content)
    expected_hashes[str(path.relative_to(config.data_dir()))] = hashlib.sha256(content).hexdigest()
    for key, result in (("assembled", row.report), ("raw", row.raw_report), ("full", row.full_report)):
        require(result is not None and result.gold_count == row.gold > 0
                and report.get(key) == result.model_dump(mode="json"),
                f"Отсутствует или не совпадает раздел сверки {key}.")


def audit(result: BenchResult, names: list[str], files: dict, usage: dict,
          expected_hashes: dict) -> dict:
    errors = []
    if result.failed or [row.tender for row in result.rows] != names:
        errors.append("Сбой пакета либо нарушены состав или порядок обработки.")
    if [row.tender for row in read_bench_rows(result.csv_path)] != names:
        errors.append("Журнал bench.csv неполон.")
    rows = {row.tender: row for row in result.rows}
    packages = []
    for name in names:
        stats = usage.get(name, {}).copy()
        stats.pop("name", None)
        empty = stats.pop("empty", set())
        opened = stats.pop("opened", {})
        problems, warnings = [], []
        row = rows.get(name)
        if not row:
            problems.append("Пакет не обработан.")
        elif row.error:
            stage = "сверка" if row.assembly else "сборка" if row.extraction else "опись или извлечение"
            problems.append(f"Не завершён этап — {stage}.")
            if row.error.startswith(("Недостаточно места", "Подмена входного эталона")):
                problems.append(row.error)
        if stats.get("model") == "ошибка":
            problems.append("Модель перестала отвечать или вернула недопустимый ответ.")
        if stats.get("ocr") == "ошибка":
            problems.append("Ошибка распознавания страницы.")
        if row:
            try:
                _outputs(row, result.report_dir, files, problems, warnings, empty, opened, expected_hashes)
            except ControlError as error:
                problems.append(str(error))
            except (OSError, ValueError, AttributeError, TypeError):
                problems.append("Отсутствует или повреждён обязательный файл стадии.")
        for path, page in sorted(empty):
            warnings.append(f"{path}, стр. {page} — распознавание завершено без текста.")
        packages.append(dict(name=name, completed=bool(row and row.full_report and not row.error),
                             errors=problems, warnings=warnings, **stats))
    return dict(packages=packages, errors=errors, bench_date=result.date)
