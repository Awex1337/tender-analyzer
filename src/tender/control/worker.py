"""Процесс без сети. Входы и результаты доступны только в каталоге этого прогона."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from contextlib import ExitStack, redirect_stdout
from dataclasses import replace
from pathlib import Path

import httpx
from PIL import Image, ImageDraw, ImageFont

from tender import config
from tender.bench import run_bench
from tender.llm.client import LLMClient, LLMError, LLMResponseError, LLMUnavailable, PromptTooLarge
from tender.pdf.ocr import CachedOcr, TesseractOcr

from .audit import audit
from .measurement import Recorder
from .protocol import PROGRAMS
from .files import ControlError, cache_files, check_inputs, checked, require, selection, space, verified_gold


class _Pipe(httpx.BaseTransport):
    """Родитель принимает только тело запроса к выбранной модели, без адреса и заголовков."""

    def handle_request(self, request):
        body = json.loads(request.content)
        # Родитель независимо задаёт параметры генерации по виду запроса.
        for key in ("max_tokens", "stream", "chat_template_kwargs"):
            body.pop(key, None)
        print(json.dumps({"query": body}), file=sys.__stdout__, flush=True)
        reply = json.loads(sys.stdin.readline())
        if reply.get("timeout"):
            raise httpx.ReadTimeout("Превышено время ожидания модели.")
        if not reply["status"]:
            raise httpx.ConnectError("Нет ответа от локальной модели.")
        return httpx.Response(reply["status"], json=reply.get("body"))


class _Client(LLMClient):
    def extract_json(self, *args, **kwargs):
        try:
            result = super().extract_json(*args, **kwargs)
        except PromptTooLarge as exc:
            self.stats["limits"].append(exc.state)
            raise
        except Exception as exc:
            self.stats["model"] = "ошибка"
            # Не переносим тело HTTP-ошибки и параметры соединения в отчёты bench.
            if isinstance(exc, LLMUnavailable):
                raise LLMUnavailable("Нет ответа локальной модели.") from None
            if isinstance(exc, LLMError):
                raise LLMResponseError("Не получен корректный ответ модели.") from None
            raise
        if self.stats["model"] != "ошибка":
            self.stats["model"] = "отвечает" if self.calls else "только кэш"
        return result


class _Engine(TesseractOcr):
    calls = 0

    def recognize(self, *args, **kwargs):
        self.calls += 1
        return super().recognize(*args, **kwargs)


class _Ocr(CachedOcr):
    def page(self, path, sha256, number):
        self.progress()
        before = self.engine.calls
        try:
            answer = super().page(path, sha256, number)
        except Exception:
            self.stats["ocr"] = "ошибка"
            raise
        if self.engine.calls == before:
            self.stats["ocr_cache_hits"] += 1
        if self.stats["ocr"] != "ошибка":
            self.stats["ocr"] = "выполнено" if self.engine.calls else "только кэш"
        self.stats["ocr_pages"] += 1
        if not answer.words and not answer.text.strip():
            self.stats["empty"].add((str(Path(path).relative_to(self.files)), number))
        return answer


def probe_ocr(settings: config.OcrSettings) -> None:
    # По одному языку: Tesseract может молча продолжить с оставшимся языком.
    image = Image.new("RGB", (360, 100), "white")
    ImageDraw.Draw(image).text((25, 10), "358", fill="black", font=ImageFont.load_default(60))
    for language in settings.lang.split("+"):
        engine = TesseractOcr(replace(settings, lang=language))
        require("358" in engine.recognize(image).text, "Не прочитан контрольный пример.")


def versions() -> dict:
    programs = {}
    # Старые протоколы не содержат unrar и lsar, поэтому PROGRAMS не расширяем.
    for command in (*PROGRAMS, "unrar", "lsar"):
        try:
            args = [command] if command in ("7z", "unrar") else [command, "--version"]
            output = subprocess.run(args, timeout=15, capture_output=True, text=True, check=True)
            programs[command] = next(s for s in output.stdout.splitlines() if s.strip())
        except (OSError, ValueError, StopIteration, subprocess.SubprocessError):
            programs[command] = "не определена"
    return programs


def ready(model: config.LLMSettings, ocr: config.OcrSettings) -> dict:
    health = {"model": "недоступна", "ocr": "ошибка", "programs": versions()}
    client = LLMClient.from_settings(model, use_cache=False, transport=_Pipe())
    try:
        client.probe()
        health["model"] = "отвечает"
    except Exception:
        pass  # Недоступность уже зафиксирована. Проверить также OCR.
    finally:
        health["probe_calls"] = client.probe_calls
        client.close()
    try:
        probe_ocr(ocr)
        health["ocr"] = "доступно"
    except Exception:
        pass
    health["ready"] = health["model"] == "отвечает" and health["ocr"] == "доступно"
    return health


def guard(run: Path) -> None:
    require(os.environ.get(config.DATA_DIR_ENV_VAR) == str(run) and config.data_dir() == run
            and checked(run).is_dir() and run.name == "data" and run.parent.parent.name == "runs"
            and re.fullmatch("[0-9a-f]{32}", run.parent.name)
            and {p.name for p in run.iterdir()} <= {"tenders", "gold", "cache"},
            "Нет нового изолированного каталога данных.")


def process(job: dict, progress=lambda: None) -> dict:
    params = job["model"]
    model = replace(config.server_defaults(params["generation"]["provider"]), model=params["model"])
    ocr = config.OcrSettings(**job["ocr"])
    health = ready(model, ocr)
    if not health["ready"] or not job.get("run"):
        return {"health": health}
    run = Path(job["run"])
    guard(run)
    names, files = job["names"], job["files"]
    selection(names, job["count"])
    before = check_inputs(run, files)
    require(cache_files(run) == job["seed"], "Начальный кэш изменён.")
    usage = {}
    current = {}
    with ExitStack() as stack:
        def make_llm(name):
            nonlocal current
            progress()
            space(run, {})
            client = _Client.from_settings(model, config.llm_cache_dir(),
                                           config.work_dir(name) / "logs/llm.jsonl", transport=_Pipe())
            stack.callback(client.close)
            current = dict(model="не требовалась", ocr="не требовалось", ocr_pages=0,
                           ocr_cache_hits=0, empty=set(), opened={}, name=name, limits=[])
            client.stats = usage[name] = current
            return client

        def make_ocr():
            reader = _Ocr(_Engine(ocr), config.ocr_cache_dir(), ocr)
            reader.stats = current
            reader.progress = progress
            reader.files = config.work_dir(current["name"]) / "files"
            return reader

        def document_started(index, total, path):
            progress()
            document = config.work_dir(current["name"]) / "files" / path
            current["opened"][path] = document.stat().st_ctime_ns

        recorder = Recorder(run, files)
        result = run_bench(names, make_llm, make_ocr, ocr_info=ocr, tag=run.parent.name,
                           commit_id=job["commit"][:12], on_progress=document_started,
                           on_evaluated=recorder.record,
                           gold_loader=lambda p: verified_gold(p, files[str(p.relative_to(run))]))
    for stats in usage.values():
        if any(not state.split for state in stats.pop("limits")):
            stats["model"] = "ошибка"
    for row in result.rows:
        usage.setdefault(row.tender, {}).update(llm_calls=row.llm_calls, cache_hits=row.cache_hits)
    report = audit(result, names, files, usage, recorder.expected)
    try:
        if not report["errors"] and all(not p["errors"] for p in report["packages"]):
            report["measurement"] = recorder.finish(names)
        require(check_inputs(run, files) == before, "Входные файлы менялись во время обработки.")
    except ControlError as exc:
        report["errors"].append(str(exc))
    return {"health": health, **report}


def main():
    with redirect_stdout(sys.stderr):
        try:
            result = process(json.loads(sys.stdin.readline()),
                             lambda: print('{"progress":true}', file=sys.__stdout__, flush=True))
        except ControlError as exc:
            result = {"errors": [str(exc)]}
        except Exception:
            result = {"errors": ["Обработка прервана. Проверьте файлы и свободное место."]}
    print(json.dumps({"result": result}), flush=True)


if __name__ == "__main__":
    main()
