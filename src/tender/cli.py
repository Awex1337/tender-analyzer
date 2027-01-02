"""Command line interface of the tender analyzer.

The module wires the loaders and the evaluator together behind three
sub-commands (``gold``, ``legacy`` and ``eval``). User facing messages are
printed in Russian, the code itself stays English-only.
"""

from __future__ import annotations

import argparse
import dataclasses
import sys
from collections import Counter
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from tender.config import (
    OCR_ENGINES,
    data_dir,
    gold_dir,
    llm_cache_dir,
    llm_settings,
    ocr_settings,
    work_dir,
)
from tender.assemble.pipeline import AssembleSummary, NoPositionsError, run_assemble
from tender.bench import print_metrics, run_bench
from tender.control.cli import add_commands as add_control_commands
from tender.evaluate import evaluate, report_markdown
from tender.extract.run import NoInventoryError, run_extract, validate_only
from tender.gold import load_gold
from tender.ingest.classify import RULES_VERSION
from tender.ingest.inventory import load_inventory
from tender.ingest.pipeline import UNVERIFIED, UnverifiedInventory, build_inventory, format_table, inventory_warning
from tender.ingest.unpack import UnpackError
from tender.jobs.commands import add_commands
from tender.legacy_io import load_legacy_xlsx
from tender.llm.client import LLMClient, LLMError
from tender.pdf.ocr import OcrUnavailable, make_ocr
from tender.schema import PositionList, load_positions, save_positions
from tender.storage_lock import storage_lock

__all__ = ["main"]

# Label used for positions without a group header (e.g. rows above the first one).
_UNGROUPED = "без группы"

# Process exit codes of the CLI.
_EXIT_OK = 0
_EXIT_ERROR = 1

# Сообщение об отсутствии описи пакета тендера.
_NO_INVENTORY = "нет описи, сначала выполните tender ingest --tender {slug}"

# Сообщение об отсутствии разобранного перечня позиций.
_NO_POSITIONS = "нет позиций, сначала выполните tender extract --tender {slug}"

# Число строк отчёта сверки, печатаемых в консоль.
_CONSOLE_ROWS = 30


def _require_file(path: str) -> Path:
    """Return ``path`` as an existing file or raise :class:`FileNotFoundError`."""
    target = Path(path)
    if not target.is_file():
        raise FileNotFoundError(f"Файл не найден: {target}")
    return target


def _group_counts(positions: PositionList) -> dict[str, int]:
    """Count positions per group header; groups are sorted by name."""
    counts = Counter(
        position.group or _UNGROUPED for position in positions.positions
    )
    return {group: counts[group] for group in sorted(counts)}


def _save_gold(target: Path, positions: PositionList) -> None:
    """Lock the destination store even when --out points outside TENDER_DATA_DIR."""
    try:
        path = target.resolve()
    except RuntimeError as error:
        raise ValueError("Не удалось разрешить путь к эталону.") from error
    # Use the same resolved path for locking and writing. A new store may
    # have no tenders or queue yet, so only the gold/<name>.json layout matters.
    reference = path.parent.name == "gold" and path.suffix.lower() == ".json"
    with storage_lock(root=path.parent.parent) if reference else nullcontext():
        # A hard link outside gold has no unique storage root. Replace just
        # the requested name instead of truncating another name's contents.
        if path.exists() and path.stat().st_nlink > 1:
            with TemporaryDirectory(dir=path.parent, prefix=".gold-") as tmp:
                staged = Path(tmp) / "gold.json"
                save_positions(staged, positions)
                staged.replace(path)
        else:
            save_positions(path, positions)


def _run_gold(args: argparse.Namespace) -> int:
    """Load the reference estimate and store it as JSON."""
    book = _require_file(args.book)
    positions = load_gold(book, args.tender)

    target = Path(args.out) if args.out else gold_dir() / f"{args.tender}.json"
    _save_gold(target, positions)

    print(f"Всего позиций: {len(positions.positions)}")
    for group, count in _group_counts(positions).items():
        print(f"  {group}: {count}")
    customer = sum(1 for position in positions.positions if position.customer_supplied)
    print(f"Позиций от заказчика: {customer}")
    print(f"Сохранено: {target}")
    return _EXIT_OK


def _run_legacy(args: argparse.Namespace) -> int:
    """Load a legacy workbook and store it as JSON."""
    source = _require_file(args.xlsx)
    positions = load_legacy_xlsx(source, args.tender)

    target = Path(args.out)
    save_positions(target, positions)

    print(f"Всего позиций: {len(positions.positions)}")
    print(f"Сохранено: {target}")
    return _EXIT_OK


def _make_llm(args: argparse.Namespace, wd: Path) -> LLMClient | None:
    """Создать клиент LLM по настройкам командной строки или вернуть ``None``."""
    if args.no_llm:
        print("LLM отключён")
        return None

    llm = None
    try:
        llm = LLMClient.from_settings(
            llm_settings(),
            cache_dir=llm_cache_dir(),
            log_path=wd / "logs" / "llm.jsonl",
            use_cache=not args.no_cache,
        )
        llm.ping()
        print(f"Модель LLM: {llm.resolved_model}")
    except LLMError as e:
        if llm is not None:
            llm.close()
        print(f"LLM недоступен ({e}), трудные ячейки пойдут в unparsed.md")
        return None
    return llm


def _make_ocr(args: argparse.Namespace) -> Any | None:
    """Создать OCR по настройкам командной строки или вернуть ``None``."""
    settings = ocr_settings()
    engine = "none" if args.no_ocr else (args.ocr or settings.engine)
    if engine == "none":
        print("OCR отключён")
        return None
    try:
        ocr = make_ocr(dataclasses.replace(settings, engine=engine))
        print(f"OCR: {engine}")
    except OcrUnavailable as e:
        print(f"OCR недоступен ({e}), сканы будут пропущены")
        return None
    return ocr


def _run_extract(args: argparse.Namespace) -> int:
    """Extract positions from the tender package using the inventory."""
    slug = args.tender
    wd = work_dir(slug)
    if not (wd / "inventory.json").is_file():
        raise ValueError(_NO_INVENTORY.format(slug=slug))

    inventory = load_inventory(wd / "inventory.json")
    if args.only is not None:
        validate_only(wd, inventory, args.only)
    warning = inventory_warning(inventory, data_dir() / "tenders" / slug / "raw", wd)
    if inventory.rules_version != RULES_VERSION:
        print(
            "Предупреждение: опись собрана старыми правилами, "
            f"выполните tender ingest --tender {slug}"
        )
    if warning and (inventory.rules_version == RULES_VERSION or warning == UNVERIFIED):
        print(f"Предупреждение: {warning} Выполните tender ingest --tender {slug}")

    llm = _make_llm(args, wd)
    ocr = _make_ocr(args)

    try:
        summary = run_extract(slug, llm, only=args.only, ocr=ocr)
    except NoInventoryError:
        raise ValueError(_NO_INVENTORY.format(slug=slug))

    for line in summary.report:
        print(line)
    print(f"Работ: {summary.works}")
    print(f"Машин: {summary.machines}")
    print(f"Трудных ячеек: {summary.hard_cells}, не разобрано: {summary.unparsed}")
    print(f"Вызовов LLM: {summary.llm_calls}")
    print(f"OCR-страниц: {summary.ocr_pages}")
    print(f"Демонтаж: {summary.dismantled}")
    print(f"Отброшено проверкой: {summary.dropped}")
    print(f"Строк таблиц не разобрано: {summary.left}")
    print(f"Время: {summary.duration_s:.1f} с")
    print("Сохранено:")
    for path in summary.saved:
        print(path)
    if args.only is not None:
        print("Диагностика одного документа. Полный перечень и Excel не менялись.")
    else:
        print(f"machines.json: {wd / 'machines.json'}")
        print(f"Отчёт: {wd / 'extract_report.md'}")
    for warning in summary.warnings:
        print(f"Предупреждение: {warning}")
    return _EXIT_OK


def _default_pred_path(slug: str, raw: bool) -> Path:
    """Путь результата по умолчанию: ``result.json``, если он свежее ``positions.json``.

    С флагом ``raw`` всегда возвращается ``positions.json``.
    """
    wd = work_dir(slug)
    from tender.safe_store import check_ready
    check_ready(wd)
    positions_path = wd / "positions.json"
    result_path = wd / "result.json"
    if raw or not result_path.is_file():
        return positions_path
    if result_path.stat().st_mtime > positions_path.stat().st_mtime:
        return result_path
    return positions_path


def _run_eval(args: argparse.Namespace) -> int:
    """Compare a prediction against the reference estimate."""
    if args.tender:
        slug = args.tender
        gold_path = Path(args.gold) if args.gold else gold_dir() / f"{slug}.json"
        pred_path = (
            Path(args.pred)
            if args.pred
            else _default_pred_path(slug, getattr(args, "raw", False))
        )
        report_path = Path(args.report) if args.report else work_dir(slug) / "eval.md"
    elif args.gold and args.pred:
        gold_path = Path(args.gold)
        pred_path = Path(args.pred)
        report_path = Path(args.report) if args.report else None
    else:
        raise ValueError("укажите --tender или --gold и --pred")

    gold = load_positions(_require_file(gold_path))
    pred = load_positions(_require_file(pred_path))
    print(f"Сверяется: {pred_path}")

    report = evaluate(gold, pred, threshold=args.threshold)
    print(report_markdown(report, max_rows=_CONSOLE_ROWS), end="")

    if report_path:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(report_markdown(report, max_rows=None), encoding="utf-8")
        print(f"Отчёт сохранён: {report_path}")
    return _EXIT_OK


def _run_assemble(args: argparse.Namespace) -> int:
    """Собрать перечень позиций тендера из разобранного ``positions.json``."""
    slug = args.tender
    wd = work_dir(slug)
    if not (wd / "positions.json").is_file():
        raise ValueError(_NO_POSITIONS.format(slug=slug))

    llm = _make_llm(args, wd)
    summary: AssembleSummary = run_assemble(slug, llm)

    print(f"Позиций в разобранном перечне: {summary.raw}")
    print(f"Позиций после объединения дубликатов: {summary.cleaned}")
    print(f"Позиций в результате: {summary.positions}")
    print(f"Работ: {summary.works}")
    print(f"Машин: {summary.machines}")
    print(f"Отброшено: {summary.rejected}")
    print(f"Конфликтов количеств: {summary.conflicts}")
    print(f"Уточнено моделью: {summary.llm_names}")
    for warning in summary.warnings:
        print(f"Предупреждение: {warning}")
    print("Сохранено:")
    for path in summary.saved:
        print(path)
    return _EXIT_OK


def _run_bench(args: argparse.Namespace) -> int:
    """Замерить качество пайплайна по списку тендеров."""
    if getattr(args, "print_metrics", False):
        print_metrics()
        return _EXIT_OK

    tenders = (
        [name.strip() for name in args.tenders.split(",") if name.strip()]
        if args.tenders
        else None
    )
    settings = ocr_settings()
    result = run_bench(
        tenders,
        make_llm=lambda slug: _make_llm(args, work_dir(slug)),
        make_ocr=lambda: _make_ocr(args),
        ocr_info=settings,
        no_llm=args.no_llm,
        assemble_only=args.assemble_only,
        tag=args.tag or "",
    )
    return _EXIT_OK if not result.failed else _EXIT_ERROR


def _run_ingest(args: argparse.Namespace) -> int:
    """Build the tender inventory from the raw folder of the tender."""
    root = data_dir()
    raw = root / "tenders" / args.tender / "raw"
    work = root / "work" / args.tender

    try:
        inv = build_inventory(raw, work, args.tender, keep=args.keep)
    except UnverifiedInventory as error:
        if not args.keep:
            raise
        print(f"Предупреждение: {error} Показана сохранённая опись.")
        inv = load_inventory(work / "inventory.json")

    print(format_table(inv))
    return _EXIT_OK


def _build_parser() -> argparse.ArgumentParser:
    """Build the parser with the ``gold``, ``legacy``, ``eval`` and ``ingest`` sub-commands."""
    parser = argparse.ArgumentParser(
        prog="tender", description="Анализ тендерных спецификаций."
    )
    subcommands = parser.add_subparsers(dest="command")

    gold = subcommands.add_parser("gold", help="Загрузить эталонную смету.")
    gold.add_argument("--book", required=True, help="Книга xlsx с листом «Мат».")
    gold.add_argument("--tender", required=True, help="Имя тендера.")
    gold.add_argument(
        "--out",
        default=None,
        help="Куда сохранить JSON (по умолчанию <data_dir>/gold/<tender>.json).",
    )
    gold.set_defaults(handler=_run_gold)

    legacy = subcommands.add_parser("legacy", help="Загрузить смету старого формата.")
    legacy.add_argument("--xlsx", required=True, help="Книга старого формата.")
    legacy.add_argument("--tender", required=True, help="Имя тендера.")
    legacy.add_argument("--out", required=True, help="Куда сохранить JSON.")
    legacy.set_defaults(handler=_run_legacy)

    evaluation = subcommands.add_parser("eval", help="Сверить результат с эталоном.")
    evaluation.add_argument("--tender", default=None, help="Имя тендера (папка в <data_dir>).")
    evaluation.add_argument("--gold", default=None, help="JSON эталона.")
    evaluation.add_argument("--pred", default=None, help="JSON результата.")
    evaluation.add_argument(
        "--threshold", type=float, default=80.0, help="Порог схожести (по умолчанию 80)."
    )
    evaluation.add_argument(
        "--report", default=None, help="Куда сохранить Markdown-отчёт."
    )
    evaluation.add_argument(
        "--raw",
        action="store_true",
        help="Всегда сверять positions.json.",
    )
    evaluation.set_defaults(handler=_run_eval)

    ingest = subcommands.add_parser("ingest", help="Собрать опись пакета тендера.")
    ingest.add_argument("--tender", required=True, help="Имя тендера (папка в <data_dir>/tenders).")
    ingest.add_argument(
        "--keep",
        action="store_true",
        help="Использовать прежнюю опись, если правила и исходные файлы не изменились.",
    )
    ingest.set_defaults(handler=_run_ingest)

    extract = subcommands.add_parser("extract", help="Разобрать пакет тендера.")
    extract.add_argument("--tender", required=True, help="Имя тендера.")
    extract.add_argument("--no-llm", action="store_true", help="Отключить LLM.")
    extract.add_argument("--no-cache", action="store_true", help="Отключить кэш LLM.")
    extract.add_argument("--only", default=None, help="Диагностика в отдельной папке по точному пути из описи.")
    extract.add_argument(
        "--ocr",
        choices=OCR_ENGINES,
        default=None,
        help="Движок OCR для сканов (по умолчанию из TENDER_OCR, иначе tesseract).",
    )
    extract.add_argument("--no-ocr", action="store_true", help="Отключить OCR (= --ocr none).")
    extract.set_defaults(handler=_run_extract)

    assemble = subcommands.add_parser("assemble", help="Собрать перечень из разобранного перечня.")
    assemble.add_argument("--tender", required=True, help="Имя тендера.")
    assemble.add_argument("--no-llm", action="store_true", help="Отключить LLM.")
    assemble.add_argument("--no-cache", action="store_true", help="Отключить кэш LLM.")
    assemble.set_defaults(handler=_run_assemble)

    bench = subcommands.add_parser("bench", help="Замерить качество по списку тендеров.")
    bench.add_argument(
        "--tenders", default=None, help="Имена тендеров через запятую (по умолчанию все)."
    )
    bench.add_argument("--no-llm", action="store_true", help="Отключить LLM.")
    bench.add_argument("--no-cache", action="store_true", help="Отключить кэш LLM.")
    bench.add_argument(
        "--ocr",
        choices=OCR_ENGINES,
        default=None,
        help="Движок OCR для сканов (по умолчанию из TENDER_OCR, иначе tesseract).",
    )
    bench.add_argument("--no-ocr", action="store_true", help="Отключить OCR (= --ocr none).")
    bench.add_argument(
        "--assemble-only",
        action="store_true",
        help="Не разбирать пакет, только собрать и сверить перечень.",
    )
    bench.add_argument("--tag", default=None, help="Метка прогона для журнала bench.csv.")
    bench.add_argument(
        "--print-metrics",
        action="store_true",
        help="Напечатать строки журнала bench.csv и не запускать замер.",
    )
    bench.set_defaults(handler=_run_bench)

    add_control_commands(subcommands)
    add_commands(subcommands)

    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the CLI.

    Args:
        argv: Command line arguments; ``sys.argv`` is used when omitted.

    Returns:
        ``0`` on success, ``1`` when a file is missing or cannot be parsed.
    """
    parser = _build_parser()
    args = parser.parse_args(argv)

    handler = getattr(args, "handler", None)
    if handler is None:  # No sub-command given: show the help and stop.
        parser.print_help()
        return _EXIT_OK

    try:
        return int(handler(args))
    except (OSError, ValueError, UnpackError, NoPositionsError) as error:
        print(f"Ошибка: {error}", file=sys.stderr)
        return _EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
