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


def add_commands(subcommands: _SubParsersAction) -> None:
    """Добавить в парсер CLI команды ``worker`` и ``job``.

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
