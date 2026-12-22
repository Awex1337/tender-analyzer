"""Замер качества пайплайна по списку тендеров.

Модуль прогоняет полный цикл (опись, разбор, сборка) по каждому тендеру, сверяет
результат с эталоном и пишет метрики в ``<data_dir>/bench.csv`` и в JSON-отчёты
``<data_dir>/bench/<дата>/<тендер>.json``.

Импорт ``tender.cli`` здесь запрещён: CLI вызывает этот модуль, а не наоборот.
"""

from __future__ import annotations

import csv
import json
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from tender.assemble.run import run_assemble
from tender.config import data_dir, gold_dir, ocr_settings, work_dir
from tender.evaluate import EvalReport, evaluate
from tender.extract.run import run_extract
from tender.ingest.classify import RULES_VERSION
from tender.ingest.inventory import load_inventory
from tender.ingest.pipeline import build_inventory
from tender.schema import load_positions

__all__ = ["BenchResult", "BenchTender", "run_bench"]

# Имена файлов в рабочем каталоге тендера.
INVENTORY_NAME = "inventory.json"
POSITIONS_NAME = "positions.json"
RESULT_NAME = "result.json"
LLM_LOG_NAME = "llm.jsonl"

# Имя журнала и каталога замера качества в <data_dir>.
BENCH_CSV_NAME = "bench.csv"
BENCH_DIR_NAME = "bench"

# Заголовок bench.csv: пробелов внутри полей нет.
CSV_HEADER = (
    "date,tag,commit,tender,model,ocr,ocr_dpi,ocr_psm,recall,precision,"
    "quantity_accuracy,unit_accuracy,category_accuracy,unit_coverage,"
    "category_coverage,raw_recall,raw_precision,raw_quantity_accuracy,gold,pred,"
    "extra,duration_s,llm_calls,cache_hits,prompt_tokens,completion_tokens"
).split(",")

# Имена колонок, которые всегда печатаются числами.
_METRIC_COLUMNS = (
    "recall",
    "precision",
    "quantity_accuracy",
    "unit_accuracy",
    "category_accuracy",
    "unit_coverage",
    "category_coverage",
)

# Ширина колонок таблицы метрик.
_NAME_WIDTH = 24
_VALUE_WIDTH = 10

# Метка тендера, у которого не удалось собрать опись или разобрать пакет.
_NO_INVENTORY = "нет описи"
_NO_POSITIONS = "нет позиций"

# Признак OCR в колонке ``ocr``.
_OCR_ON = "да"
_OCR_OFF = "нет"

# Пустая ячейка числовой колонки.
_BLANK = ""


@dataclass(slots=True)
class BenchTender:
    """Итог замера по одному тендеру.

    Attributes:
        tender: Имя тендера (каталог в ``<data_dir>/tenders``).
        report: Отчёт сверки собранного перечня с эталоном.
        raw_report: Отчёт сверки перечня до сборки.
        gold: Число позиций в эталоне.
        pred: Число позиций в собранном перечне.
        extra: Число лишних позиций собранного перечня.
        duration_s: Длительность прогона тендера в секундах.
        llm_calls: Число запросов к модели за прогон тендера.
        cache_hits: Число попаданий в кэш ответов за прогон тендера.
        prompt_tokens: Суммарные токены промптов реальных вызовов.
        completion_tokens: Суммарные токены ответов реальных вызовов.
        model: Имя модели или пустая строка.
        ocr: Признак использования OCR.
        ocr_dpi: Разрешение рендера страницы для OCR.
        ocr_psm: Режим разметки страницы Tesseract.
        error: Текст ошибки прогона тендера или пустая строка.
    """

    tender: str
    report: EvalReport | None = None
    raw_report: EvalReport | None = None
    gold: int = 0
    pred: int = 0
    extra: int = 0
    duration_s: float = 0.0
    llm_calls: int = 0
    cache_hits: int = 0
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    model: str = ""
    ocr: str = _OCR_OFF
    ocr_dpi: int = 0
    ocr_psm: int = 0
    error: str = ""


@dataclass(slots=True)
class BenchResult:
    """Итог замера качества по всем тендерам.

    Attributes:
        date: Метка прогона ``YYYYmmdd-HHMMSS``, она же имя каталога отчётов.
        rows: Итоги по тендерам в порядке обхода.
        csv_path: Путь журнала ``bench.csv``.
        report_dir: Каталог JSON-отчётов прогона.
        failed: Число тендеров, упавших в этом прогоне.
    """

    date: str
    rows: list[BenchTender] = field(default_factory=list)
    csv_path: Path | None = None
    report_dir: Path | None = None
    failed: int = 0


def _percent(value: float) -> str:
    """Доля в виде процента: ``0.833`` -> ``83.3%``."""
    return f"{value * 100:.1f}%"


def _number(value: float | None) -> str:
    """Число для CSV: пустая строка для ``None``, иначе знак с тремя знаками после запятой."""
    if value is None:
        return _BLANK
    return f"{value:.3f}"


def _integer(value: int | None) -> str:
    """Целое для CSV: пустая строка для ``None``."""
    if value is None:
        return _BLANK
    return str(value)


def _git_commit() -> str:
    """Короткий хеш текущего коммита или пустая строка, если git недоступен."""
    try:
        output = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if output.returncode != 0:
        return ""
    return output.stdout.strip()


def _default_tenders() -> list[str]:
    """Имена тендеров, у которых есть и сырая папка, и эталонный лист."""
    tenders_root = data_dir() / "tenders"
    if not tenders_root.is_dir():
        return []
    gold = gold_dir()
    return sorted(
        entry.name
        for entry in tenders_root.iterdir()
        if entry.is_dir() and (gold / f"{entry.name}.json").is_file()
    )


def _ensure_inventory(slug: str) -> None:
    """Собрать опись пакета, если её нет или она собрана старыми правилами."""
    wd = work_dir(slug)
    path = wd / INVENTORY_NAME
    if path.is_file():
        if load_inventory(path).rules_version == RULES_VERSION:
            return
    raw = data_dir() / "tenders" / slug / "raw"
    if not raw.is_dir():
        raise FileNotFoundError(f"сырая папка не найдена: {raw}")
    build_inventory(raw, wd, slug, keep=False)


def _log_offset(path: Path) -> int:
    """Размер журнала вызовов LLM до прогона: по нему отбираются новые строки."""
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _new_lines(path: Path, offset: int) -> list[str]:
    """Строки журнала, дописанные после ``offset``; битый файл даёт пустой список."""
    try:
        with path.open("r", encoding="utf-8") as stream:
            stream.seek(offset)
            return stream.read().splitlines()
    except OSError:
        return []


def _tokens(lines: list[str]) -> tuple[int | None, int | None]:
    """Суммы ``prompt_tokens`` и ``completion_tokens`` по строкам журнала.

    Строки попаданий в кэш несут ``null`` и в сумму не попадают; если реальных
    вызовов не было, обе суммы остаются ``None``.
    """
    prompts: list[int] = []
    completions: list[int] = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict):
            continue
        for key, target in (("prompt_tokens", prompts), ("completion_tokens", completions)):
            value = entry.get(key)
            if isinstance(value, int):
                target.append(value)
    if not prompts and not completions:
        return None, None
    return sum(prompts), sum(completions)


def _model_name(llm: Any) -> str:
    """Имя модели клиента LLM: разрешённое, из настроек или пустое."""
    if llm is None:
        return ""
    resolved = getattr(llm, "resolved_model", None)
    if isinstance(resolved, str) and resolved:
        return resolved
    model = getattr(llm, "model", None)
    return model if isinstance(model, str) else ""


def _report_json(report: EvalReport) -> dict[str, Any]:
    """Отчёт сверки как словарь для записи в JSON."""
    return report.model_dump(mode="json")


def _write_report_json(path: Path, report: EvalReport | None, raw: EvalReport | None) -> None:
    """Записать отчёты сверки тендера: собранный перечень и перечень до сборки."""
    payload: dict[str, Any] = {"assembled": _report_json(report) if report else None}
    if raw is not None and raw is not report:
        payload["raw"] = _report_json(raw)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _csv_row(item: BenchTender, date: str, tag: str, commit: str) -> list[str]:
    """Строка ``bench.csv`` по итогу тендера."""
    report = item.report
    raw = item.raw_report
    return [
        date,
        tag,
        commit,
        item.tender,
        item.model,
        item.ocr,
        str(item.ocr_dpi),
        str(item.ocr_psm),
        _percent(report.recall) if report else _BLANK,
        _percent(report.precision) if report else _BLANK,
        _percent(report.quantity_accuracy) if report else _BLANK,
        _percent(report.unit_accuracy) if report else _BLANK,
        _percent(report.category_accuracy) if report else _BLANK,
        _percent(report.unit_coverage) if report else _BLANK,
        _percent(report.category_coverage) if report else _BLANK,
        _percent(raw.recall) if raw else _BLANK,
        _percent(raw.precision) if raw else _BLANK,
        _percent(raw.quantity_accuracy) if raw else _BLANK,
        str(item.gold),
        str(item.pred),
        str(item.extra),
        f"{item.duration_s:.1f}",
        str(item.llm_calls),
        str(item.cache_hits),
        _integer(item.prompt_tokens),
        _integer(item.completion_tokens),
    ]


def _append_csv(path: Path, rows: list[list[str]]) -> None:
    """Дописать строки в ``bench.csv``, создав файл с заголовком при необходимости."""
    path.parent.mkdir(parents=True, exist_ok=True)
    new_file = not path.exists()
    with path.open("a", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        if new_file:
            writer.writerow(CSV_HEADER)
        writer.writerows(rows)


def _print_table(rows: list[BenchTender]) -> None:
    """Напечатать таблицу метрик по тендерам."""
    headers = ("тендер", "recall", "precision", "кол-во", "ед.", "кат.", "лишние")
    widths = [_NAME_WIDTH] + [_VALUE_WIDTH] * (len(headers) - 1)
    table = [
        [
            item.tender,
            _percent(item.report.recall) if item.report else "ошибка",
            _percent(item.report.precision) if item.report else "",
            _percent(item.report.quantity_accuracy) if item.report else "",
            _percent(item.report.unit_accuracy) if item.report else "",
            _percent(item.report.category_accuracy) if item.report else "",
            str(item.extra),
        ]
        for item in rows
    ]
    for cells in table:
        for index, cell in enumerate(cells):
            widths[index] = max(widths[index], len(cell))

    print(" | ".join(header.ljust(width) for header, width in zip(headers, widths)))
    print("-+-".join("-" * width for width in widths))
    for cells in table:
        print(" | ".join(cell.ljust(width) for cell, width in zip(cells, widths)))


def run_bench(
    tenders: list[str] | None = None,
    make_llm: Callable[[str], Any] | None = None,
    make_ocr: Callable[[], Any] | None = None,
    ocr_info: Any = None,
    no_llm: bool = False,
    assemble_only: bool = False,
    tag: str = "",
) -> BenchResult:
    """Замерить качество пайплайна по списку тендеров.

    Для каждого тендера собирается опись (если её нет или она устарела), пакет
    разбирается и собирается, после чего результат сверяется с эталоном дважды:
    по ``positions.json`` (до сборки) и по ``result.json``. Ошибка одного
    тендера не останавливает остальные, но помечает прогон как неуспешный.

    Args:
        tenders: Имена тендеров; ``None`` — все тендеры с эталонным листом.
        make_llm: Функция ``slug -> LLMClient`` или ``None``.
        make_ocr: Функция без аргументов, возвращающая OCR или ``None``.
        ocr_info: Настройки OCR: берутся ``dpi`` и ``psm``.
        no_llm: LLM не используется.
        assemble_only: Разбор пакета не запускается, только сборка и сверка.
        tag: Метка прогона, попадает в колонку ``tag`` журнала.

    Returns:
        :class:`BenchResult` с итогами, путями журнала и каталога отчётов.
    """
    started = datetime.now()
    date = started.strftime("%Y%m%d-%H%M%S")
    root = data_dir()
    report_dir = root / BENCH_DIR_NAME / date
    csv_path = root / BENCH_CSV_NAME
    commit = _git_commit()

    names = list(tenders) if tenders else _default_tenders()
    dpi = int(getattr(ocr_info, "dpi", 0) or 0)
    psm = int(getattr(ocr_info, "psm", 0) or 0)

    result = BenchResult(date=date, report_dir=report_dir, csv_path=csv_path)
    if not names:
        print("Нет тендеров с эталонным листом — замер не выполнялся")
        return result

    for slug in names:
        item = _run_one(
            slug,
            make_llm,
            make_ocr,
            no_llm,
            assemble_only,
            dpi,
            psm,
            report_dir,
        )
        result.rows.append(item)
        if item.error:
            result.failed += 1
            print(f"{slug}: ошибка: {item.error}")

    _append_csv(
        csv_path, [_csv_row(item, date, tag, commit) for item in result.rows]
    )
    _print_table(result.rows)
    print(f"Тендеров: {len(result.rows)}, с ошибками: {result.failed}")
    print(f"Журнал: {csv_path}")
    print(f"Отчёты: {report_dir}")
    return result


def _run_one(
    slug: str,
    make_llm: Callable[[str], Any] | None,
    make_ocr: Callable[[], Any] | None,
    no_llm: bool,
    assemble_only: bool,
    dpi: int,
    psm: int,
    report_dir: Path,
) -> BenchTender:
    """Прогнать один тендер целиком; любая ошибка становится его ``error``."""
    item = BenchTender(tender=slug, ocr_dpi=dpi, ocr_psm=psm)
    wd = work_dir(slug)
    log_path = wd / "logs" / LLM_LOG_NAME
    offset = _log_offset(log_path)
    started = time.monotonic()

    llm: Any = None
    ocr: Any = None
    try:
        gold = load_positions(gold_dir() / f"{slug}.json")
        item.gold = len(gold.positions)

        _ensure_inventory(slug)

        if not assemble_only:
            llm = None if no_llm else (make_llm(slug) if make_llm else None)
            ocr = None if no_llm else (make_ocr() if make_ocr else None)
            item.model = _model_name(llm)
            item.ocr = _OCR_ON if ocr is not None else _OCR_OFF
            run_extract(slug, llm=llm, only=None, ocr=ocr)

        run_assemble(slug, llm=None if no_llm else llm)

        positions_path = wd / POSITIONS_NAME
        result_path = wd / RESULT_NAME
        if not positions_path.is_file():
            raise FileNotFoundError(_NO_POSITIONS)

        item.raw_report = evaluate(load_positions(positions_path), gold)
        if result_path.is_file():
            item.report = evaluate(load_positions(result_path), gold)
        else:
            item.report = item.raw_report

        item.pred = item.report.pred_count
        item.extra = item.report.extra
        _write_report_json(report_dir / f"{slug}.json", item.report, item.raw_report)
    except Exception as error:  # noqa: BLE001 - сбой одного тендера не роняет замер
        item.error = str(error)
    finally:
        item.duration_s = time.monotonic() - started
        item.llm_calls = int(getattr(llm, "calls", 0) or 0)
        item.cache_hits = int(getattr(llm, "cache_hits", 0) or 0)
        item.prompt_tokens, item.completion_tokens = _tokens(_new_lines(log_path, offset))
        if not item.model:
            item.model = _model_name(llm)
    return item
