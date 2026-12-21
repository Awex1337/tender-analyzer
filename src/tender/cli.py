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
from pathlib import Path

from tender.config import (
    OCR_ENGINES,
    data_dir,
    gold_dir,
    llm_cache_dir,
    llm_settings,
    ocr_settings,
    work_dir,
)
from tender.evaluate import evaluate, report_markdown
from tender.extract.run import NoInventoryError, run_extract
from tender.gold import load_gold
from tender.ingest.classify import RULES_VERSION
from tender.ingest.inventory import load_inventory
from tender.ingest.pipeline import build_inventory, format_table
from tender.ingest.unpack import UnpackError
from tender.legacy_io import load_legacy_xlsx
from tender.llm.client import LLMClient, LLMError
from tender.pdf.ocr import OcrUnavailable, make_ocr
from tender.schema import PositionList, load_positions, save_positions

__all__ = ["main"]

# Label used for positions without a group header (e.g. rows above the first one).
_UNGROUPED = "без группы"

# Process exit codes of the CLI.
_EXIT_OK = 0
_EXIT_ERROR = 1

# Сообщение об отсутствии описи пакета тендера.
_NO_INVENTORY = "нет описи, сначала выполните tender ingest --tender {slug}"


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


def _run_gold(args: argparse.Namespace) -> int:
    """Load the reference estimate and store it as JSON."""
    book = _require_file(args.book)
    positions = load_gold(book, args.tender)

    target = Path(args.out) if args.out else gold_dir() / f"{args.tender}.json"
    save_positions(target, positions)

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


def _run_extract(args: argparse.Namespace) -> int:
    """Extract positions from the tender package using the inventory."""
    slug = args.tender
    wd = work_dir(slug)
    if not (wd / "inventory.json").is_file():
        raise ValueError(_NO_INVENTORY.format(slug=slug))

    if load_inventory(wd / "inventory.json").rules_version != RULES_VERSION:
        print(
            "Предупреждение: опись собрана старыми правилами, "
            f"выполните tender ingest --tender {slug}"
        )

    llm = None
    if args.no_llm:
        print("LLM отключён")
    else:
        settings = llm_settings()
        llm = LLMClient.from_settings(
            settings,
            cache_dir=llm_cache_dir(),
            log_path=wd / "logs" / "llm.jsonl",
            use_cache=not args.no_cache,
        )
        try:
            llm.resolve_model()
            print(f"Модель LLM: {llm.resolved_model}")
        except LLMError as e:
            print(f"LLM недоступен ({e}), трудные ячейки пойдут в unparsed.md")
            llm = None

    settings = ocr_settings()
    engine = "none" if args.no_ocr else (args.ocr or settings.engine)
    ocr = None
    if engine == "none":
        print("OCR отключён")
    else:
        try:
            ocr = make_ocr(dataclasses.replace(settings, engine=engine))
            print(f"OCR: {engine}")
        except OcrUnavailable as e:
            print(f"OCR недоступен ({e}), сканы будут пропущены")
            ocr = None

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
    print(f"Время: {summary.duration_s:.1f} с")
    print("Сохранено:")
    for path in summary.saved:
        print(path)
    print(f"machines.json: {work_dir(slug) / 'machines.json'}")
    print(f"Отчёт: {work_dir(slug) / 'extract_report.md'}")
    for warning in summary.warnings:
        print(f"Предупреждение: {warning}")
    return _EXIT_OK


def _run_eval(args: argparse.Namespace) -> int:
    """Compare a prediction against the reference estimate."""
    if args.tender:
        slug = args.tender
        gold_path = Path(args.gold) if args.gold else gold_dir() / f"{slug}.json"
        pred_path = Path(args.pred) if args.pred else work_dir(slug) / "positions.json"
        report_path = Path(args.report) if args.report else work_dir(slug) / "eval.md"
    elif args.gold and args.pred:
        gold_path = Path(args.gold)
        pred_path = Path(args.pred)
        report_path = Path(args.report) if args.report else None
    else:
        raise ValueError("укажите --tender или --gold и --pred")

    gold = load_positions(_require_file(gold_path))
    pred = load_positions(_require_file(pred_path))

    report = evaluate(gold, pred, threshold=args.threshold)
    text = report_markdown(report)
    print(text, end="")

    if report_path:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(text, encoding="utf-8")
        print(f"Отчёт сохранён: {report_path}")
    return _EXIT_OK


def _run_ingest(args: argparse.Namespace) -> int:
    """Build the tender inventory from the raw folder of the tender."""
    root = data_dir()
    raw = root / "tenders" / args.tender / "raw"
    work = root / "work" / args.tender

    inv = build_inventory(raw, work, args.tender, keep=args.keep)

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
    evaluation.set_defaults(handler=_run_eval)

    ingest = subcommands.add_parser("ingest", help="Собрать опись пакета тендера.")
    ingest.add_argument("--tender", required=True, help="Имя тендера (папка в <data_dir>/tenders).")
    ingest.add_argument(
        "--keep",
        action="store_true",
        help="Не пересобирать опись, если она уже есть в рабочей папке.",
    )
    ingest.set_defaults(handler=_run_ingest)

    extract = subcommands.add_parser("extract", help="Разобрать пакет тендера.")
    extract.add_argument("--tender", required=True, help="Имя тендера.")
    extract.add_argument("--no-llm", action="store_true", help="Отключить LLM.")
    extract.add_argument("--no-cache", action="store_true", help="Отключить кэш LLM.")
    extract.add_argument("--only", default=None, help="Разобрать только указанный документ.")
    extract.add_argument(
        "--ocr",
        choices=OCR_ENGINES,
        default=None,
        help="Движок OCR для сканов (по умолчанию из TENDER_OCR, иначе tesseract).",
    )
    extract.add_argument("--no-ocr", action="store_true", help="Отключить OCR (= --ocr none).")
    extract.set_defaults(handler=_run_extract)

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
    except (FileNotFoundError, ValueError, UnpackError) as error:
        print(f"Ошибка: {error}", file=sys.stderr)
        return _EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
