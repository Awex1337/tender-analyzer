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

from .files import (COUNT, PROJECT, ControlError, cache_files, copy_files, load_kit,
                    publish, read, require, run_path, space, verify)
from .launch import launch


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
    return launch(parameters(model), None)


def summary(folder: Path, run_id: str) -> dict:
    path = run_path(folder, run_id) / "run.json"
    require(path.is_file(), "Нет протокола. Прогон отсутствует или был прерван.")
    report = read(path)
    require(report["id"] == run_id, "Номер прогона в протоколе не совпадает.")
    return report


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


def _finish(report: dict) -> None:
    packages = report["packages"]
    if not packages:
        packages.extend(dict(name=name, completed=False, errors=["Нет подтверждения завершения."],
                             warnings=[]) for name in report["names"])
    failed = (report["errors"] or not report.get("health", {}).get("ready")
              or [p["name"] for p in packages] != report["names"]
              or any(p["errors"] or not p["completed"] for p in packages))
    review = report["dirty"] or any(p["warnings"] for p in packages)
    report["status"] = "ошибка" if failed else "проверить" if review else "успех"
    report["accepted"] = report["status"] == "успех"
    report["finished"] = _now()


def start(folder: Path, model: str, previous: str | None = None, *, count=COUNT) -> dict:
    kit = load_kit(folder, count)
    job = dict(**parameters(model), names=kit["names"], files=kit["files"], count=count)
    seed = _seed(folder, previous, job)
    space(folder / "runs", {**kit["files"], **seed}, run=True)
    run_id = uuid4().hex
    root = run_path(folder, run_id)
    run = root / "data"
    initial = environment()
    report = dict(**initial, **job, id=run_id, started=_now(), finished=None,
                  mode="автоматический", cache_from=previous, initial_cache=seed,
                  temperature=0, unknown=["квантование", "контекст сервера", "зерно генерации"],
                  packages=[], status="не завершён", accepted=False, errors=[])
    root.mkdir(mode=0o700)
    print(f"Прогон {run_id}", flush=True)
    protocol = root / "run.json"
    publish(protocol, report)
    stage = "Копирование"
    try:
        run.mkdir()
        copy_files(folder / "kit", run, kit["files"])
        if seed:
            old = run_path(folder, previous) / "data/cache"
            (run / "cache").mkdir()
            copy_files(old, run / "cache", seed)
        verify(folder / "kit", kit["files"])
        stage = "Проверка готовности и обработка"
        report.update(launch(dict(**job, run=str(run), commit=report["commit"], seed=seed), run))
        stage = "Проверка сохранности"
        verify(folder / "kit", kit["files"])
        require(read(folder / "kit.json") == kit, "Описание комплекта изменилось во время замера.")
        report["cache"] = cache_files(run)
        space(run, {})
        if environment() != initial:
            report["errors"].append("Версия или состояние проекта изменились во время замера.")
    except (Exception, KeyboardInterrupt) as exc:
        problem = str(exc) if isinstance(exc, ControlError) else "сбой или прерывание"
        report["errors"].append(f"{stage} — {problem}.")
    _finish(report)
    publish(protocol, report)
    return report
