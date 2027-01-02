"""Команды владельца. Названия пакетов выводятся только при выборе."""

from pathlib import Path

from tender.config import data_dir

from .files import ControlError, checked, prepare, require, selection
from .runner import check, start, summary


def _choose(source: Path) -> list[str]:
    root = checked(source / "tenders")
    options = sorted(p.name for p in root.iterdir() if not p.is_symlink() and p.is_dir()
                     and p.name.isprintable() and not p.name.startswith("."))
    for number, name in enumerate(options, 1):
        print(f"{number}. {name}")
    numbers = input("Выберите один или несколько пакетов. Введите номера через пробел: ").split()
    require(all(n.isdecimal() and 1 <= int(n) <= len(options) for n in numbers),
            "Такого номера нет в списке.")
    names = [options[int(n) - 1] for n in numbers]
    selection(names)
    print(f"Выбраны пакеты в порядке обработки (всего {len(names)})", *names, sep="\n")
    require(input("Скопировать исходники и эталоны? Введите да для подтверждения: ").strip().lower() == "да",
            "Копирование отменено.")
    return names


def _show(report: dict) -> int:
    health = report.get("health")
    if health:
        print(f"Модель — {health['model']}. Распознавание — {health['ocr']}.")
        if not health["ready"]:
            print("Проверьте запуск локального сервера, точное имя модели и оба языка Tesseract.")
    for error in report.get("errors", []):
        print(error)
    if "status" not in report:
        ok = health and health["ready"]
        print("Комплект и обработчик готовы." if ok else "После исправления повторите проверку.")
        return 0 if ok else 1
    packages = report["packages"]
    total = len(report["names"])
    completed = sum(p["completed"] for p in packages)
    failed = total - sum(p["completed"] and not p["errors"] for p in packages)
    warnings = sum(bool(p["warnings"]) for p in packages)
    print(f"Выбрано {total}, обработано {completed}, с предупреждениями {warnings}, "
          f"с ошибками или не завершено {failed}.")
    print(f"Статус — {report['status']}. Допуск к приёмке — {'да' if report['accepted'] else 'нет'}.")
    if report["dirty"]:
        print("В проекте есть незакоммиченные изменения.")
    if not report["accepted"]:
        print("Исходные данные сохранены. Проверьте локальный run.json. Повтор создаст новый прогон.")
    return {"успех": 0, "проверить": 2}.get(report["status"], 1)


def handle(args) -> int:
    folder = Path(args.folder)
    try:
        if args.action == "prepare":
            source = checked(data_dir())
            prepare(source, folder, _choose(source))
            print("Комплект готов. Рабочие данные не изменены.")
            return 0
        if args.action == "check":
            return _show(check(folder, args.model))
        if args.action == "run":
            return _show(start(folder, args.model, args.cache_from, idle_timeout=args.idle_timeout))
        if args.action in ("quality", "compare"):
            from .report import generate

            ids = [args.id] if args.action == "quality" else [args.before, args.after]
            result, code = generate(folder, ids)
            print(result)
            return code
        return _show(summary(folder, args.id))
    except (Exception, KeyboardInterrupt) as exc:
        if args.action in ("quality", "compare"):
            label = ("Достоверное сравнение невозможно" if args.action == "compare"
                     else "Сводка недоступна")
            print(f"{label}. Проверьте комплект, завершение прогонов, методику, отчёты, журналы и права.")
            return 1
        stage = {"prepare": "Подготовка", "check": "Проверка", "run": "Замер", "summary": "Просмотр"}
        message = str(exc) if isinstance(exc, ControlError) else "Проверьте пути, права, место и окружение."
        print(f"Этап «{stage[args.action]}» не завершён. {message}")
        print("Исходники не изменены. Повторите операцию. Для новой подготовки выберите новую папку.")
        return 1


def add_commands(subcommands):
    parser = subcommands.add_parser("bench-control", help="Изолированный контрольный замер.")
    actions = parser.add_subparsers(dest="action", required=True)
    for action, text in (("prepare", "Выбрать пакеты и создать серию."),
                         ("check", "Проверить комплект, модель и распознавание."),
                         ("run", "Выполнить новый замер."), ("summary", "Показать технический итог."),
                         ("quality", "Точные показатели одного прогона."),
                         ("compare", "Сравнить исходный и проверяемый прогоны.")):
        command = actions.add_parser(action, help=text)
        command.add_argument("folder", help="Абсолютный путь к папке серии вне проекта.")
        if action in ("check", "run"):
            command.add_argument("--model", required=True, help="Идентификатор загруженной модели.")
        if action == "run":
            command.add_argument("--idle-timeout", type=int, default=7200,
                                 help="Допустимое время без прогресса в секундах (по умолчанию 7200).")
            command.add_argument("--cache-from", help="Номер прогона без технических ошибок для копирования кэша.")
        if action in ("summary", "quality"):
            command.add_argument("id", help="Номер прогона.")
        if action == "compare":
            command.add_argument("before", help="Номер исходного прогона.")
            command.add_argument("after", help="Номер проверяемого прогона.")
        command.set_defaults(handler=handle)
