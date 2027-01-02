"""Одинаковые проверки при завершении, просмотре и выборе источника кэша."""

import csv
import json
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from tender import config
from tender.llm.generation import conditions

from .files import CACHE_KEY, ControlError, _open, selection

PROGRAMS = ("tesseract", "soffice", "unar", "7z")
LIBRARIES = ("httpx", "numpy", "openpyxl", "pdfplumber", "pdfminer.six", "pillow",
             "pydantic", "pypdfium2", "pytesseract", "python-docx", "rapidfuzz")

Counter = Annotated[int, Field(ge=0)]
Text = Annotated[str, Field(min_length=1)]
RunId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class _Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


class _File(_Strict):
    sha256: Digest
    bytes: Counter


class _Model(_Strict):
    model: Text
    timeout: float
    max_chars: int
    generation: dict | None = None


class _Ocr(_Strict):
    engine: Literal["tesseract"]
    lang: Text
    dpi: int
    psm: int
    min_conf: float
    timeout: float


class _Health(_Strict):
    ready: bool
    model: Literal["отвечает", "недоступна"]
    ocr: Literal["доступно", "ошибка"]
    programs: dict[str, Text]
    probe_calls: Counter


class _Package(_Strict):
    name: Text
    completed: bool
    errors: list[Text]
    warnings: list[Text]
    model: Literal["не требовалась", "отвечает", "только кэш", "ошибка"] | None = None
    ocr: Literal["не требовалось", "выполнено", "только кэш", "ошибка"] | None = None
    llm_calls: Counter | None = None
    cache_hits: Counter | None = None
    ocr_pages: Counter | None = None
    ocr_cache_hits: Counter | None = None

    def failed(self):
        return (not self.completed or bool(self.errors) or self.model == "ошибка" or self.ocr == "ошибка")

    def check_usage(self):
        if self.failed():
            return
        model = "отвечает" if self.llm_calls else "только кэш" if self.cache_hits else "не требовалась"
        ocr = "не требовалось" if not self.ocr_pages else (
            "только кэш" if self.ocr_cache_hits == self.ocr_pages else "выполнено")
        if (None in (self.llm_calls, self.cache_hits, self.ocr_cache_hits, self.ocr_pages)
                or self.ocr_cache_hits > self.ocr_pages or self.model != model or self.ocr != ocr):
            raise ValueError


class _Measurement(_Strict):
    method: Counter
    sha256: Digest


class _Report(_Strict):
    id: RunId
    series_id: RunId | None = None
    commit: str = Field(pattern=r"^[0-9a-f]{40}$")
    dirty: bool
    python: Text
    rules_version: Counter
    uv_lock: Digest
    libraries: dict[str, Text] = Field(min_length=1)
    started: Text
    finished: Text | None
    names: list[Text]
    count: int
    files: dict[str, _File] = Field(min_length=1)
    mode: Literal["автоматический"]
    temperature: int
    unknown: list[Text]
    model: _Model
    ocr: _Ocr
    cache_from: RunId | None
    initial_cache: dict[str, _File]
    cache: dict[str, _File] | None = None
    health: _Health | None = None
    bench_date: Text | None = None
    measurement: _Measurement | None = None
    errors: list[Text]
    packages: list[_Package]
    status: Literal["не завершён", "ошибка", "проверить", "успех"]
    accepted: bool

    def check_settings(self):
        defaults = config.OcrSettings()
        # Прежние протоколы содержат только имя, таймаут и размер входа.
        spec = self.model.generation
        if spec is None:
            if "generation" in self.model.model_fields_set:
                raise ValueError
            timeout = 300.0
        else:
            provider = spec["provider"]
            timeout = config.server_defaults(provider).timeout
            if json.dumps(spec, sort_keys=True) != json.dumps(conditions(provider), sort_keys=True):
                raise ValueError
        if (self.temperature != 0 or self.model.model == "auto"
                or self.model.timeout != timeout
                or self.model.max_chars != config.DEFAULT_LLM_MAX_CHARS
                or any(getattr(defaults, k) != v for k, v in self.ocr.model_dump().items())
                or not self.libraries.keys() >= set(LIBRARIES)
                or self.rules_version < 1
                or (self.health and not self.health.programs.keys() >= set(PROGRAMS))):
            raise ValueError

    def check_cache(self, data: Path):
        # Предварительный запрос не пишет в кэш. Ответы рабочих запросов
        # доступны уже следующим запросам того же пакета и всей серии.
        if (any(not CACHE_KEY.fullmatch(key) or not entry.bytes for key, entry in self.cache.items())
                or any(self.cache.get(key) != entry for key, entry in self.initial_cache.items())):
            raise ValueError
        new = self.cache.keys() - self.initial_cache.keys()
        answers = sum(key.startswith("llm/") for key in new)
        pages = len(new) - answers
        available = any(key.startswith("llm/") for key in self.initial_cache)
        scans = any(key.startswith("ocr/") for key in self.initial_cache)
        written = recognized = 0
        with _open(data / "bench.csv") as stream:
            rows = list(csv.DictReader(line.decode("utf-8") for line in stream))
        for p, row in zip(self.packages, rows, strict=True):
            if self.measurement and (
                row["date"] != self.bench_date or row["tag"] != self.id
                or row["commit"] != self.commit[:12] or row["ocr"] != "да"
                or int(row["ocr_dpi"]) != self.ocr.dpi or int(row["ocr_psm"]) != self.ocr.psm
            ):
                raise ValueError
            if (row["tender"] != p.name or row["model"] != self.model.model
                    or int(row["llm_calls"]) != p.llm_calls or int(row["cache_hits"]) != p.cache_hits):
                raise ValueError
            recognized += p.ocr_pages - p.ocr_cache_hits
            scans = scans or p.ocr_pages > p.ocr_cache_hits
            if p.ocr_cache_hits and not scans:
                raise ValueError

            # С версии 2 журнал учитывает каждую попытку, кэш — только успехи.
            hits = fresh = calls = 0
            log = data / "work" / p.name / "logs" / "llm.jsonl"
            if log.exists() or p.llm_calls or p.cache_hits:
                with _open(log) as stream:
                    for line in stream:
                        entry = json.loads(line)
                        if entry["model"] != self.model.model or type(entry["cache_hit"]) is not bool:
                            raise ValueError
                        if self.model.generation:
                            if (entry["provider"] != self.model.generation["provider"]
                                    or type(entry["success"]) is not bool
                                    or entry["temperature"] != self.temperature
                                    or entry["timeout"] != self.model.timeout):
                                raise ValueError
                            calls += not entry["cache_hit"]
                            if not entry["success"]:
                                if entry["cache_hit"]:
                                    raise ValueError
                                continue
                            if entry["finish_reason"] != ("cache" if entry["cache_hit"] else "stop"):
                                raise ValueError
                        if entry["cache_hit"]:
                            if not available:
                                raise ValueError
                            hits += 1
                        else:
                            available = True
                            fresh += 1
            if self.model.generation and calls != p.llm_calls:
                raise ValueError
            if hits != p.cache_hits or fresh > p.llm_calls or (not self.model.generation
                                                              and bool(fresh) != bool(p.llm_calls)):
                raise ValueError
            written += fresh
        if answers != written or pages != recognized:
            raise ValueError

    def outcome(self, data: Path):
        self.check_settings()
        selection(self.names, self.count)
        start = datetime.fromisoformat(self.started)
        if not start.tzinfo or self.cache_from == self.id or (not self.cache_from and self.initial_cache):
            raise ValueError
        if self.finished is None:
            if self.packages or self.bench_date or self.cache is not None or self.errors or self.health:
                raise ValueError
            return "не завершён"
        if datetime.fromisoformat(self.finished) < start or [p.name for p in self.packages] != self.names:
            raise ValueError
        if self.health and self.health.ready != (
                self.health.model == "отвечает" and self.health.ocr == "доступно" and self.health.probe_calls > 0):
            raise ValueError
        for package in self.packages:
            package.check_usage()
        if self.errors or any(p.failed() for p in self.packages) or not self.health or not self.health.ready:
            return "ошибка"
        if self.cache is None or not self.bench_date:
            raise ValueError
        self.check_cache(data)
        datetime.strptime(self.bench_date, "%Y%m%d-%H%M%S")
        return "проверить" if self.dirty or any(p.warnings for p in self.packages) else "успех"


def validate(report: dict, run_id: str, kit: dict, data: Path, *, finishing=False) -> dict:
    try:
        parsed = _Report.model_validate(report)
        outcome = parsed.outcome(data)
        if (parsed.id != run_id or parsed.series_id != kit.get("series_id")
                or parsed.names != kit["names"] or report["files"] != kit["files"]
                or (not finishing and (parsed.status != outcome or parsed.accepted != (outcome == "успех")))):
            raise ValueError
    except (ControlError, OSError, csv.Error, KeyError, TypeError, ValueError):
        raise ControlError("Протокол неполон или противоречив. Приёмка и перенос кэша запрещены.") from None
    if finishing:
        return dict(report, status=outcome, accepted=outcome == "успех")
    return report
