"""Подкоманды очереди задач: ``worker`` и служебная ``job``.

Импорт ``tender.cli`` выполняется внутри функций-обработчиков: CLI подключает
этот модуль, а обработчик ``job``, в свою очередь, вызывает функции CLI, и
прямой импорт на верхнем уровне дал бы циклическую зависимость.
"""

from __future__ import annotations

import argparse
from argparse import _SubParsersAction

from tender.config import work_dir

__all__ = ["add_commands"]


def _run_worker(args: argparse.Namespace) -> int:
    """Обслуживать очередь задач; ``--once`` — обработать одну задачу и выйти."""
    from tender.jobs.worker import run_worker

    run_worker(once=args.once)
    return 0


def _run_job(args: argparse.Namespace) -> int:
    """Выполнить одно задание очереди отдельным процессом."""
    from tender.cli import _make_llm, _make_ocr
    from tender.jobs.queue import read_job
    from tender.jobs.runner import run_job

    job = read_job(args.id)
    ns = argparse.Namespace(
        no_llm=job.no_llm,
        no_cache=False,
        ocr=None,
        no_ocr=job.no_ocr,
    )
    status = run_job(
        args.id,
        lambda slug: _make_llm(ns, work_dir(slug)),
        lambda: _make_ocr(ns),
    )
    return 0 if status.state == "done" else 1


def _run_ui(args: argparse.Namespace) -> int:
    """Запустить приложение и воркер очереди одной командой."""
    from tender.ui.launch import install_shortcuts, run_ui

    if args.install_shortcut:
        for path in install_shortcuts():
            print(f"Ярлык создан: {path}")
        print("Изменили настройки TENDER_* — создайте ярлыки заново")
        return 0

    try:
        code = run_ui(
            port=args.port,
            open_browser=not args.no_browser,
            network=args.network or args.new_password,
            change_password=args.new_password,
        )
    except (ValueError, OSError) as error:
        if not args.pause:
            raise
        print(f"Не получилось: {error}")
        code = 1
    # Ctrl+C и закрытие окна сюда не доходят: run_ui завершает программу сам.
    if args.pause:
        try:
            input("Чтобы закрыть это окно, нажмите Enter.")
        except EOFError:
            pass
    return code


def add_commands(subcommands: _SubParsersAction) -> None:
    """Добавить в парсер CLI команды ``worker``, ``job`` и ``ui``.

    Args:
        subcommands: Объект, возвращённый ``add_subparsers`` парсера CLI.
    """
    worker = subcommands.add_parser("worker", help="Обслуживать очередь задач.")
    worker.add_argument(
        "--once",
        action="store_true",
        help="Обработать одну задачу из очереди и завершиться.",
    )
    worker.set_defaults(handler=_run_worker)

    job = subcommands.add_parser(
        "job", help="Служебная: выполнить одно задание очереди."
    )
    job.add_argument("--id", required=True, help="Номер задания очереди.")
    job.set_defaults(handler=_run_job)

    ui = subcommands.add_parser("ui", help="Запустить приложение и воркер очереди.")
    ui.add_argument("--port", type=int, default=8501, help="Порт сервера (по умолчанию 8501).")
    ui.add_argument(
        "--no-browser",
        action="store_true",
        help="Не открывать страницу браузера.",
    )
    ui.add_argument(
        "--network",
        action="store_true",
        help="Пускать с других компьютеров; вход по паролю, его покажет терминал.",
    )
    ui.add_argument(
        "--new-password",
        action="store_true",
        help="То же, что --network, но с новым паролем; прежний перестанет действовать.",
    )
    ui.add_argument(
        "--pause",
        action="store_true",
        help="Для ярлыка: не закрывать окно с сообщением, пока не нажат Enter.",
    )
    ui.add_argument(
        "--install-shortcut",
        action="store_true",
        help="Создать ярлыки, обычный и с доступом по паролю, и не запускать приложение.",
    )
    ui.set_defaults(handler=_run_ui)
