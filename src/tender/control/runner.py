"""Подготовка параметров и публикация протокола одного прогона."""

from __future__ import annotations

import os
import platform
import re
import subprocess
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from uuid import uuid4

from tender import config
from tender.ingest.classify import RULES_VERSION
from tender.ingest.inventory import sha256_file

from .files import (COUNT, PROJECT, ControlError, cache_files, check_inputs, copy_files, directory, load_kit,
                    publish, read, require, run_path, space, verify)
from .launch import launch
from .protocol import validate


def _now():
    return datetime.now(UTC).isoformat()


def parameters(model: str) -> dict:
    require(model != "auto" and re.fullmatch(r"[\w][\w./@+-]*", model),
            "Укажите точный идентификатор загруженной модели LM Studio.")
    require(os.environ.get(config.LLM_BASE_ENV_VAR, config.DEFAULT_LLM_BASE) == config.DEFAULT_LLM_BASE,
            "Для замера разрешён только стандартный локальный LM Studio.")
    ocr = config.OcrSettings()
    return dict(model=dict(model=model, timeout=config.DEFAULT_LLM_TIMEOUT,
                           max_chars=config.DEFAULT_LLM_MAX_CHARS),
                ocr=dict(engine=ocr.engine, lang=ocr.lang, dpi=ocr.dpi, psm=ocr.psm,
                         timeout=ocr.timeout, min_conf=ocr.min_conf))


def environment() -> dict:
    def git(*args):
        return subprocess.check_output(
            ["git", "--no-optional-locks", *args], cwd=PROJECT, stderr=subprocess.DEVNULL,
            text=True, timeout=15,
        ).strip()

    libraries = ("httpx", "numpy", "openpyxl", "pdfplumber", "pdfminer.six", "pillow",
                 "pydantic", "pypdfium2", "pytesseract", "python-docx", "rapidfuzz")
    return dict(commit=git("rev-parse", "HEAD"), dirty=bool(git("status", "--porcelain")),
                python=platform.python_version(), rules_version=RULES_VERSION,
                uv_lock=sha256_file(PROJECT / "uv.lock"),
                libraries={key: version(key) for key in libraries})


def check(folder: Path, model: str, *, count=COUNT) -> dict:
    kit = load_kit(folder, count)
    environment()
    require(os.access(folder / "runs", os.W_OK), "Нет права записи в каталог прогонов.")
    space(folder / "runs", kit["files"], run=True)
    return launch(dict(**parameters(model), _source=Path(kit["source"]), _folder=folder), None)


def summary(folder: Path, run_id: str) -> dict:
    path = run_path(folder, run_id) / "run.json"
    require(path.is_file(), "Нет протокола. Прогон отсутствует или был прерван.")
    try:
        return validate(read(path), run_id, read(folder / "kit.json"))
    except (OSError, ValueError):
        raise ControlError("Не читается протокол или описание комплекта. Допуск запрещён.") from None


def _seed(folder, previous, job):
    if not previous:
        return {}
    report = summary(folder, previous)
    require(report["status"] in {"успех", "проверить"}
            and all(report[key] == job[key] for key in ("names", "files", "model", "ocr")),
            "Нужен завершённый прогон той же серии без технических ошибок с теми же настройками.")
    hashes = cache_files(run_path(folder, previous) / "data")
    require(hashes == report["cache"], "Исходный кэш изменён.")
    return hashes


def start(folder: Path, model: str, previous: str | None = None, *, count=COUNT,
          idle_timeout: int = 7200) -> dict:
    require(idle_timeout > 0, "Предел ожидания должен быть положительным.")
    kit = load_kit(folder, count)
    job = dict(**parameters(model), names=kit["names"], files=kit["files"], count=count)
    seed = _seed(folder, previous, job)
    run_id = uuid4().hex
    root = run_path(folder, run_id)
    with directory(root.parent) as runs:
        space(folder / "runs", {**kit["files"], **seed}, run=True)
        initial = environment()
        with runs.create(run_id) as destination:
            return _execute(destination, kit, job, seed, initial, previous, idle_timeout)


def _execute(destination, kit, job, seed, initial, previous, idle_timeout):
    root = destination.path
    run_id, folder = root.name, root.parent.parent
    run = root / "data"
    report = dict(**initial, **job, id=run_id, started=_now(), finished=None,
                  mode="автоматический", cache_from=previous, initial_cache=seed,
                  temperature=0, unknown=["квантование", "контекст сервера", "зерно генерации"],
                  packages=[], status="не завершён", accepted=False, errors=[])
    print(f"Прогон {run_id}", flush=True)
    publish(destination, "run.json", validate(report, run_id, kit))
    stage = "Копирование"
    try:
        with destination.create("data") as data:
            copy_files(folder / "kit", data, kit["files"])
            if seed:
                old = run_path(folder, previous) / "data/cache"
                with data.create("cache") as cache:
                    copy_files(old, cache, seed)
            verify(folder / "kit", kit["files"])
            before = check_inputs(run, kit["files"])
            data.confirm()
            stage = "Проверка готовности и обработка"
            result = launch(dict(**job, run=str(run), commit=report["commit"], seed=seed,
                                 _source=Path(kit["source"]), _folder=folder,
                                 _directory=data, _timeout=idle_timeout), run)
            report.update(result)
            stage = "Проверка сохранности"
            data.confirm()
            require(check_inputs(run, kit["files"]) == before, "Входные копии менялись во время замера.")
        verify(folder / "kit", kit["files"])
        require(read(folder / "kit.json") == kit, "Описание комплекта изменилось во время замера.")
        report["cache"] = cache_files(run)
        space(run, {})
        if environment() != initial:
            report["errors"].append("Версия или состояние проекта изменились во время замера.")
    except (Exception, KeyboardInterrupt) as exc:
        problem = str(exc).rstrip(".") if isinstance(exc, ControlError) else "сбой или прерывание"
        report["errors"].append(f"{stage} — {problem}.")
    if not report["packages"]:
        report["packages"] = [dict(name=name, completed=False, errors=["Нет подтверждения завершения."],
                                   warnings=[]) for name in report["names"]]
    report["finished"] = _now()
    report = validate(report, run_id, kit, finishing=True)
    publish(destination, "run.json", report)
    return report
