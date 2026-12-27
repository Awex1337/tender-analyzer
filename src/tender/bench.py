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

from tender.assemble.pipeline import AssembleSummary, run_assemble
from tender.config import DEFAULT_OCR_DPI, DEFAULT_OCR_PSM, data_dir, gold_dir, work_dir
from tender.evaluate import EvalReport, EvaluationTrace, evaluate
from tender.extract.run import ExtractSummary, run_extract
from tender.full_list import full_positions, load_full_rows
from tender.ingest.classify import RULES_VERSION
from tender.ingest.inventory import load_inventory
from tender.ingest.pipeline import build_inventory
from tender.schema import Position, PositionList, load_positions

_Observer = Callable[[str, str, PositionList, list[Position], EvaluationTrace, EvalReport], None]

__all__ = [
    "BenchResult",
    "BenchRow",
    "BenchTender",
    "bench_history",
    "print_metrics",
    "read_bench_rows",
    "regression_warning",
    "run_bench",
]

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

# Настройки OCR, записываемые в журнал, когда они не переданы вызывающим кодом.
_DEFAULT_OCR_DPI = DEFAULT_OCR_DPI
_DEFAULT_OCR_PSM = DEFAULT_OCR_PSM

# Пустая ячейка числовой колонки.
_BLANK = ""

# Порог регрессии полноты: доля (3 процентных пункта).
_RECALL_DROP = 0.03

# Разделитель колонок в выводе ``--print-metrics``.
_TAB = "\t"

# Имена колонок ``bench.csv``, по которым ищется предыдущий прогон тендера.
_COMPARE_COLUMNS = ("tender", "model", "ocr", "ocr_dpi", "ocr_psm")


@dataclass(slots=True)
class BenchTender:
    """Итог замера по одному тендеру.

    Attributes:
        tender: Имя тендера (каталог в ``<data_dir>/tenders``).
        report: Отчёт сверки собранного перечня с эталоном.
        raw_report: Отчёт сверки перечня до сборки.
        full_report: Отчёт сверки полного перечня: все прочитанные строки, лишнее в нём допустимо.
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
    full_report: EvalReport | None = None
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
    #: Предыдущий прогон того же тендера с той же моделью и настройками OCR.
    previous: BenchRow | None = None
    # Для технической проверки. Форматы CSV и JSON сверки не меняются.
    extraction: ExtractSummary | None = None
    assembly: AssembleSummary | None = None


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


@dataclass(slots=True)
class BenchRow:
    """Одна строка журнала ``bench.csv``, прочитанная с диска.

    Attributes:
        date: Метка прогона ``YYYYmmdd-HHMMSS``.
        tag: Метка прогона из колонки ``tag``.
        commit: Короткий хеш коммита.
        tender: Имя тендера.
        model: Имя модели.
        ocr: Признак использования OCR.
        ocr_dpi: Разрешение рендера страницы для OCR.
        ocr_psm: Режим разметки страницы Tesseract.
        recall: Полнота сверки в долях или ``None``.
        values: Значения всех колонок строки в порядке заголовка ``bench.csv``.
    """

    date: str
    tag: str
    commit: str
    tender: str
    model: str
    ocr: str
    ocr_dpi: str
    ocr_psm: str
    recall: float | None
    values: list[str] = field(default_factory=list)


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


def _parse_recall(value: str) -> float | None:
    """Полнота из колонки ``bench.csv`` (доля) или ``None`` для пустой ячейки."""
    text = value.strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _row_from_values(values: list[str]) -> BenchRow | None:
    """Строка журнала по её ячейкам; строка короче заголовка отбрасывается."""
    if len(values) < len(CSV_HEADER):
        return None
    cells = dict(zip(CSV_HEADER, values))
    return BenchRow(
        date=cells["date"],
        tag=cells["tag"],
        commit=cells["commit"],
        tender=cells["tender"],
        model=cells["model"],
        ocr=cells["ocr"],
        ocr_dpi=cells["ocr_dpi"],
        ocr_psm=cells["ocr_psm"],
        recall=_parse_recall(cells["recall"]),
        values=values,
    )


def read_bench_rows(path: Path | None = None) -> list[BenchRow]:
    """Прочитать журнал ``bench.csv`` и вернуть его строки в порядке записи.

    Args:
        path: Путь журнала; по умолчанию ``<data_dir>/bench.csv``.

    Returns:
        Строки журнала; отсутствующий или пустой файл даёт пустой список.
    """
    target = Path(path) if path is not None else data_dir() / BENCH_CSV_NAME
    if not target.is_file():
        return []
    with target.open("r", encoding="utf-8", newline="") as stream:
        rows = list(csv.reader(stream))
    if not rows:
        return []
    return [row for row in (_row_from_values(values) for values in rows[1:]) if row]


def print_metrics(path: Path | None = None) -> list[str]:
    """Напечатать строки журнала ``bench.csv`` с разделителями-табуляциями.

    Ничего не вычисляется: на экран попадают только уже записанные строки,
    включая заголовок. Пустые строки журнала пропускаются.

    Args:
        path: Путь журнала; по умолчанию ``<data_dir>/bench.csv``.

    Returns:
        Напечатанные строки без завершающих переводов строк.
    """
    target = Path(path) if path is not None else data_dir() / BENCH_CSV_NAME
    if not target.is_file():
        print(f"Журнал не найден: {target}")
        return []
    with target.open("r", encoding="utf-8", newline="") as stream:
        rows = [row for row in csv.reader(stream) if any(cell.strip() for cell in row)]
    lines = [_TAB.join(row) for row in rows]
    for line in lines:
        print(line)
    return lines


def _report_payload(path: Path) -> dict[str, Any]:
    """Содержимое JSON-отчёта прогона или пустой словарь, если файл не читается."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _missed_names(report: Any) -> set[str]:
    """Наименования позиций из ``missed`` отчёта сверки."""
    names: set[str] = set()
    for position in (report or {}).get("missed") or []:
        if isinstance(position, dict) and position.get("name"):
            names.add(str(position["name"]))
    return names


def _load_report_missed(path: Path) -> set[str]:
    """Наименования ненайденных позиций отчёта сверки ``path``."""
    return _missed_names(_report_payload(path).get("assembled"))


def bench_history(
    tender: str,
    model: str,
    ocr: str,
    ocr_dpi: int,
    ocr_psm: int,
    path: Path | None = None,
) -> BenchRow | None:
    """Последняя строка журнала того же тендера с той же моделью и настройками OCR.

    Args:
        tender: Имя тендера.
        model: Имя модели.
        ocr: Признак использования OCR.
        ocr_dpi: Разрешение рендера страницы для OCR.
        ocr_psm: Режим разметки страницы Tesseract.
        path: Путь журнала; по умолчанию ``<data_dir>/bench.csv``.

    Returns:
        Предыдущая строка журнала или ``None``, если такой строки нет.
    """
    wanted = (tender, model, ocr, str(ocr_dpi), str(ocr_psm))
    found: BenchRow | None = None
    for row in read_bench_rows(path):
        current = (row.tender, row.model, row.ocr, row.ocr_dpi, row.ocr_psm)
        if current == wanted:
            found = row
    return found


def regression_warning(
    tender: str, previous: BenchRow, current: EvalReport | None
) -> str | None:
    """Сообщение о падении полноты тендера или ``None``, если падения нет.

    Падением считается снижение полноты больше чем на :data:`_RECALL_DROP`
    (3 процентных пункта). К сообщению добавляются наименования позиций, которые
    в предыдущем прогоне были найдены, а теперь попали в ``missed``: они берутся
    из отчёта ``<data_dir>/bench/<дата предыдущего прогона>/<тендер>.json``.

    Args:
        tender: Имя тендера.
        previous: Строка журнала предыдущего прогона того же тендера.
        current: Отчёт сверки текущего прогона.

    Returns:
        Готовый текст предупреждения или ``None``.
    """
    if current is None or previous.recall is None:
        return None
    drop = previous.recall - current.recall
    if drop <= _RECALL_DROP:
        return None

    lines = [
        f"ВНИМАНИЕ: полнота {tender} упала с {_percent(previous.recall)} "
        f"до {_percent(current.recall)}"
    ]
    # Позиции, которых нет в ``missed`` предыдущего прогона: значит, тогда они
    # были найдены, а теперь пропали.
    earlier = _load_report_missed(
        data_dir() / BENCH_DIR_NAME / previous.date / f"{tender}.json"
    )
    lost = sorted(_missed_names(current.model_dump(mode="json")) - earlier)
    if lost:
        lines.append("Ранее найдены и теперь не найдены:")
        lines.extend(f"  {name}" for name in lost)
    return "\n".join(lines)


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


def _write_report_json(
    path: Path, report: EvalReport | None, raw: EvalReport | None, full: EvalReport | None = None
) -> None:
    """Записать отчёты сверки тендера: собранный перечень, перечень до сборки и полный."""
    payload: dict[str, Any] = {"assembled": _report_json(report) if report else None}
    if raw is not None and raw is not report:
        payload["raw"] = _report_json(raw)
    if full is not None:
        payload["full"] = _report_json(full)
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
        _number(report.recall) if report else _BLANK,
        _number(report.precision) if report else _BLANK,
        _number(report.quantity_accuracy) if report else _BLANK,
        _number(report.unit_accuracy) if report else _BLANK,
        _number(report.category_accuracy) if report else _BLANK,
        _number(report.unit_coverage) if report else _BLANK,
        _number(report.category_coverage) if report else _BLANK,
        _number(raw.recall) if raw else _BLANK,
        _number(raw.precision) if raw else _BLANK,
        _number(raw.quantity_accuracy) if raw else _BLANK,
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


def _print_full(rows: list[BenchTender]) -> None:
    """Напечатать полноту полного перечня: он меряется отдельно, лишние строки в нём не ошибка."""
    found = [(item.tender, item.full_report) for item in rows if item.full_report is not None]
    if not found:
        return
    print("Полный перечень, все прочитанные строки:")
    for tender, report in found:
        print(
            f"{tender.ljust(_NAME_WIDTH)} | {_percent(report.recall).ljust(_VALUE_WIDTH)} | "
            f"найдено {report.matched} из {report.gold_count}, строк {report.pred_count}"
        )


def run_bench(
    tenders: list[str] | None = None,
    make_llm: Callable[[str], Any] | None = None,
    make_ocr: Callable[[], Any] | None = None,
    ocr_info: Any = None,
    no_llm: bool = False,
    assemble_only: bool = False,
    tag: str = "",
    ocr_dpi: int = _DEFAULT_OCR_DPI,
    ocr_psm: int = _DEFAULT_OCR_PSM,
    commit_id: str | None = None,
    gold_loader: Callable[[Path], PositionList] | None = None,
    on_progress: Callable[[int, int, str], None] | None = None,
    on_evaluated: _Observer | None = None,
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
        ocr_dpi: Разрешение рендера страницы для OCR; берётся из ``ocr_info``, если оно передано.
        ocr_psm: Режим разметки страницы Tesseract; берётся из ``ocr_info``, если оно передано.
        commit_id: Короткий хеш из родительского процесса, когда Git не смонтирован.
        gold_loader: Необязательная проверка эталона при загрузке контрольной копии.
        on_progress: Уведомление о начале разбора документа.
        on_evaluated: Сохранение фактических пар контрольного замера.

    Returns:
        :class:`BenchResult` с итогами, путями журнала и каталога отчётов.
    """
    started = datetime.now()
    date = started.strftime("%Y%m%d-%H%M%S")
    root = data_dir()
    report_dir = root / BENCH_DIR_NAME / date
    csv_path = root / BENCH_CSV_NAME
    commit = _git_commit() if commit_id is None else commit_id

    names = list(tenders) if tenders else _default_tenders()
    # Без ``ocr_info`` в журнал попадают настройки по умолчанию: те же, что и в CLI.
    dpi = int(getattr(ocr_info, "dpi", 0) or ocr_dpi)
    psm = int(getattr(ocr_info, "psm", 0) or ocr_psm)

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
            gold_loader,
            on_progress,
            on_evaluated,
        )
        result.rows.append(item)
        if item.error:
            result.failed += 1
            print(f"{slug}: ошибка: {item.error}")

    rows = [_csv_row(item, date, tag, commit) for item in result.rows]
    # Предупреждения собираются до записи журнала: иначе предыдущим прогоном
    # становится только что дописанная строка и прогон сравнивается с собой.
    warnings = []
    for item in result.rows:
        if item.error or item.previous is None:
            continue
        warning = regression_warning(item.tender, item.previous, item.report)
        if warning:
            warnings.append(warning)

    _append_csv(csv_path, rows)
    _print_table(result.rows)
    _print_full(result.rows)
    for warning in warnings:
        print(warning)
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
    gold_loader: Callable[[Path], PositionList] | None = None,
    on_progress: Callable[[int, int, str], None] | None = None,
    on_evaluated: _Observer | None = None,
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
        # Клиент создаётся один раз: его имя попадает и в строку журнала, и в ключ поиска
        # предыдущего прогона, иначе строки журнала никогда не совпадают.
        llm = None if no_llm else (make_llm(slug) if make_llm else None)
        item.model = _model_name(llm)
        # Признак OCR берётся до прогона: он же записывается в строку журнала.
        # OCR не зависит от LLM, поэтому ``no_llm`` его не выключает.
        ocr = None if assemble_only else (make_ocr() if make_ocr else None)
        item.ocr = _OCR_ON if ocr is not None else _OCR_OFF

        # Предыдущий прогон ищется по тем же значениям, что и в строку журнала.
        item.previous = bench_history(slug, item.model, item.ocr, item.ocr_dpi, item.ocr_psm)

        gold = (gold_loader or load_positions)(gold_dir() / f"{slug}.json")
        item.gold = len(gold.positions)

        _ensure_inventory(slug)

        if not assemble_only:
            progress = {"on_progress": on_progress} if on_progress else {}
            item.extraction = run_extract(slug, llm=llm, only=None, ocr=ocr, **progress)

        item.assembly = run_assemble(slug, llm=llm)

        positions_path = wd / POSITIONS_NAME
        result_path = wd / RESULT_NAME
        if not positions_path.is_file():
            raise FileNotFoundError(_NO_POSITIONS)

        def measured(kind: str, pred: PositionList, originals: list[Position]) -> EvalReport:
            if on_evaluated is None:
                return evaluate(gold, pred)
            trace = EvaluationTrace()
            report = evaluate(gold, pred, trace=trace)
            on_evaluated(slug, kind, gold, originals, trace, report)
            return report

        item.raw_report = evaluate(gold, load_positions(positions_path))
        if result_path.is_file():
            assembled = load_positions(result_path)
            item.report = measured("assembled", assembled, assembled.positions)
            rows = load_full_rows(wd)
            full = PositionList(tender=slug, origin="pipeline", positions=full_positions(rows))
            item.full_report = measured("full", full, [row.position for row in rows])
        else:
            item.report = item.raw_report

        item.pred = item.report.pred_count
        item.extra = item.report.extra
        _write_report_json(
            report_dir / f"{slug}.json", item.report, item.raw_report, item.full_report
        )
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
