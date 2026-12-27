"""Одинаковые проверки при завершении, просмотре и выборе источника кэша."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from .files import ControlError, selection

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


class _Report(_Strict):
    id: RunId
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
    errors: list[Text]
    packages: list[_Package]
    status: Literal["не завершён", "ошибка", "проверить", "успех"]
    accepted: bool

    def outcome(self):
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
        datetime.strptime(self.bench_date, "%Y%m%d-%H%M%S")
        return "проверить" if self.dirty or any(p.warnings for p in self.packages) else "успех"


def validate(report: dict, run_id: str, kit: dict, *, finishing=False) -> dict:
    try:
        parsed = _Report.model_validate(report)
        outcome = parsed.outcome()
        if (parsed.id != run_id or parsed.names != kit["names"] or report["files"] != kit["files"]
                or (not finishing and (parsed.status != outcome or parsed.accepted != (outcome == "успех")))):
            raise ValueError
    except (ControlError, KeyError, TypeError, ValueError):
        raise ControlError("Протокол неполон или противоречив. Приёмка и перенос кэша запрещены.") from None
    if finishing:
        return dict(report, status=outcome, accepted=outcome == "успех")
    return report
