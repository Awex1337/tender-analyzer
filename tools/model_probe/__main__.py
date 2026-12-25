"""Запуск пробы: ``uv run python -m tools.model_probe run <файл пробы>``."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from tender.config import llm_settings
from tender.llm.client import LLMClient, LLMError

from .ask import ask_all
from .data import Answers, Probe, load_probe, save
from .prepare import prepare_tender
from .score import summary, write_details, write_lost


def _prepare(args: argparse.Namespace) -> None:
    """Собрать файл пробы из готовых перечней."""
    tenders = []
    for item in args.tenders:
        slug, _, title = item.partition("=")
        tender = prepare_tender(slug, title or slug, args.causes)
        tenders.append(tender)
        print(f"{slug}: строк {len(tender.rows)}, "
              f"вопросов о повторах {len(tender.twins)}, о составе {len(tender.parts)}")  # fmt: skip
    save(args.probe, Probe(tenders=tenders))


def _run(args: argparse.Namespace) -> None:
    """Задать вопросы модели и показать итог."""
    probe = load_probe(args.probe)
    if args.tenders:
        wanted = args.tenders.split(",")
        probe.tenders = [tender for tender in probe.tenders if tender.name in wanted]
    folder = _folder(args)
    client = LLMClient.from_settings(llm_settings(), cache_dir=folder / "кэш")
    try:
        answers = ask_all(client, probe, folder / "журнал", with_passport=not args.no_passport)
    finally:
        client.close()
    save(folder / "ответы.json", answers)
    _show(probe, answers, folder)


def _folder(args: argparse.Namespace) -> Path:
    """Папка с ответами рядом с файлом пробы."""
    mode = "без-паспорта" if args.no_passport else "с-паспортом"
    return args.probe.with_name(f"{args.probe.stem}-{mode}")


def _report(args: argparse.Namespace) -> None:
    """Пересчитать итог по сохранённым ответам, модель не нужна."""
    folder = _folder(args)
    text = (folder / "ответы.json").read_text(encoding="utf-8")
    _show(load_probe(args.probe), Answers.model_validate_json(text), folder)


def _show(probe: Probe, answers: Answers, folder: Path) -> None:
    """Напечатать итог и записать его рядом с подробностями."""
    print("Сверяю с книгой, это около минуты.", flush=True)
    text, scores = summary(probe, answers)
    (folder / "итог.txt").write_text(text + "\n", encoding="utf-8")
    write_details(folder / "подробно.csv", probe, answers, scores)
    write_lost(folder / "потерянные-пары.csv", scores)
    print(f"\n{text}\n\nИтог и все ответы: {folder}")


def main(argv: list[str] | None = None) -> int:
    """Разобрать команду и выполнить её."""
    parser = argparse.ArgumentParser(prog="model_probe", description="Проба локальной модели.")
    commands = parser.add_subparsers(required=True)

    prepare = commands.add_parser("prepare", help="Собрать файл пробы (данные уже разобраны).")
    prepare.add_argument("probe", type=Path)
    prepare.add_argument("--causes", type=Path, required=True, help="Таблица разбора лишних строк.")
    prepare.add_argument("--tenders", nargs="+", required=True, help="папка=название в таблице")
    prepare.set_defaults(call=_prepare)

    run = commands.add_parser("run", help="Спросить модель и показать итог.")
    run.add_argument("probe", type=Path)
    run.add_argument("--tenders", help="Только эти тендеры, через запятую.")
    run.add_argument("--no-passport", action="store_true", help="Не давать модели паспорт объекта.")
    run.set_defaults(call=_run)

    report = commands.add_parser("report", help="Пересчитать итог без модели.")
    report.add_argument("probe", type=Path)
    report.add_argument("--no-passport", action="store_true", help="Прогон без паспорта объекта.")
    report.set_defaults(call=_report)

    args = parser.parse_args(argv)
    try:
        args.call(args)
    except LLMError as error:
        print(f"\nОстановлено: {error}\nЗапустите ту же команду ещё раз: "
              "готовые ответы сохранены.", file=sys.stderr)  # fmt: skip
        return 1
    except (OSError, ValueError) as error:
        print(f"Ошибка: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
