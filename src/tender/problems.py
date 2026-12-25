"""Что не вошло в перечень тендера и почему.

Сводка собирается по описи, отчётам обработки и последнему заданию. Она нужна,
чтобы пропажа документа была видна сотруднику, а не терялась в журнале.
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Literal

from pydantic import BaseModel, Field

from tender.assemble.store import read_json_list
from tender.config import work_dir
from tender.extract.base import MachineItem, WorkItem
from tender.extract.run import is_supported
from tender.ingest.dedup import norm_name
from tender.ingest.formats import unreadable_text
from tender.ingest.inventory import DocType, DocumentRecord, load_inventory
from tender.ingest.unpack import ARCHIVE_EXTS
from tender.jobs.queue import latest_processing
from tender.jobs.runner import NO_LLM_WARNING
from tender.schema import Position, load_positions

__all__ = [
    "Problems",
    "extract_reasons",
    "find_problems",
    "record_reasons",
    "report_warnings",
]

# Состояние модели: работала, не работала вовсе, связь прерывалась.
LlmState = Literal["ok", "none", "broken"]

# Причины, по которым документ не прочитан.
_SAME_NAME_PDF = "есть PDF с тем же именем, проверьте, тот ли это чертёж"
_NOT_SUPPORTED = "участвует, но не разбирается"
_ANSWER_BOOK = "похоже на книгу сметчика, в обработку не пошла"

# Начала предупреждений описи: первое — причина, второе — просто сведения.
_READ_ERROR = "не удалось прочитать"
_SHORTENED = "имя сокращено"

# Начало предупреждения о сбое извлечения и вид предупреждения о пропущенной странице.
_EXTRACT_ERROR = "ошибка извлечения"
_SKIPPED_PAGE_RE = re.compile(r"стр\. (\d+) — (.*), страница пропущена")

# Пометки документов без позиций.
_SCAN_MARK = "скан"
_NO_HEADER_MARK = "не найдена строка заголовков"

# Признаки прерванной связи с моделью в предупреждениях.
_LLM_BROKEN = ("LLM недоступен", "LLM-классификация недоступна")

# Заголовок раздела предупреждений в отчётах извлечения и сборки.
_WARNINGS_HEADING = "## Предупреждения"


class Problems(BaseModel):
    """Документы, не вошедшие в перечень, и состояние модели.

    Attributes:
        unread: Непрочитанные документы: путь и причина.
        empty: Прочитанные документы без позиций: путь и пометка (может быть пустой).
        copies: Документы, исключённые как копии другого формата: путь и путь копии.
        llm: Состояние модели при последней обработке.
    """

    unread: list[tuple[str, str]] = Field(default_factory=list)
    empty: list[tuple[str, str]] = Field(default_factory=list)
    copies: list[tuple[str, str]] = Field(default_factory=list)
    llm: LlmState = "ok"


def _dwg_reason(
    record: DocumentRecord, documents: list[DocumentRecord], default: str
) -> str | None:
    """Причина для DWG: ``None``, если тот же чертёж участвует в PDF из той же папки."""
    path = PurePosixPath(record.path)
    name = norm_name(path.stem)
    same_name = [
        other
        for other in documents
        if other.ext.lower() == ".pdf" and norm_name(PurePosixPath(other.path).stem) == name
    ]
    if any(o.relevant and PurePosixPath(o.path).parent == path.parent for o in same_name):
        return None
    return _SAME_NAME_PDF if same_name else default


def _is_failure(record: DocumentRecord, warning: str) -> bool:
    """Говорит ли предупреждение описи о том, что документ не прочитан."""
    if warning.startswith(_READ_ERROR) or record.status == "not_converted":
        return True
    return record.ext.lower() in ARCHIVE_EXTS and not warning.startswith(_SHORTENED)


def record_reasons(record: DocumentRecord, documents: list[DocumentRecord]) -> list[str]:
    """Причины, по которым документ описи не прочитан.

    Формат определяется по пути, а не по тексту предупреждений: у тендеров,
    обработанных раньше, такого текста нет.

    Args:
        record: Запись описи.
        documents: Все записи описи: среди них ищется PDF того же чертежа.

    Returns:
        Причины по порядку; пустой список — документ прочитан.
    """
    # О точной копии файла сообщает запись, которая осталась.
    if record.duplicate_reason == "same_hash":
        return []

    reasons: list[str] = []
    unreadable = unreadable_text(record.path)
    if unreadable is not None:
        if record.ext.lower() == ".dwg":
            unreadable = _dwg_reason(record, documents, unreadable)
        if unreadable is not None:
            reasons.append(unreadable)
    elif record.relevant and not is_supported(record.doc_type, record.ext):
        reasons.append(_NOT_SUPPORTED)

    if record.doc_type == DocType.ANSWER_BOOK:
        reasons.append(_ANSWER_BOOK)
    reasons.extend(w for w in dict.fromkeys(record.warnings) if _is_failure(record, w))
    return reasons


def report_warnings(path: Path) -> list[str]:
    """Пункты раздела «Предупреждения» отчёта; нет файла — пустой список."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        return []

    result: list[str] = []
    inside = False
    for line in lines:
        if line.startswith("## "):
            inside = line.strip() == _WARNINGS_HEADING
        elif inside and line.startswith("- "):
            result.append(line.removeprefix("- "))
    return result


def extract_reasons(warnings: list[str], paths: list[str]) -> dict[str, list[str]]:
    """Сбои извлечения по документам.

    Пропущенные страницы одного документа собираются в одну причину.

    Args:
        warnings: Предупреждения извлечения вида «путь: текст».
        paths: Пути документов описи.

    Returns:
        Причины по пути документа; остальные предупреждения пропускаются.
    """
    reasons: dict[str, list[str]] = {}
    pages: dict[str, list[tuple[str, str]]] = {}
    for warning in warnings:
        owners = [path for path in paths if warning.startswith(f"{path}: ")]
        if not owners:
            continue
        owner = max(owners, key=len)
        text = warning.removeprefix(f"{owner}: ")
        if text.startswith(_EXTRACT_ERROR):
            reasons.setdefault(owner, []).append(text)
        elif (match := _SKIPPED_PAGE_RE.fullmatch(text)) is not None:
            pages.setdefault(owner, []).append((match.group(1), match.group(2)))

    for owner, skipped in pages.items():
        numbers = ", ".join(number for number, _ in skipped)
        reasons.setdefault(owner, []).append(
            f"не прочитаны страницы {numbers}: {skipped[0][1]}"
        )
    return reasons


def _used_files(folder: Path) -> set[str]:
    """Документы, из которых взята хотя бы одна позиция, работа или машина."""
    positions = [
        *load_positions(folder / "positions.json").positions,
        *read_json_list(folder / "dismantled.json", Position),
    ]
    items = [
        *read_json_list(folder / "works.json", WorkItem),
        *read_json_list(folder / "machines.json", MachineItem),
    ]
    return {source.file for position in positions for source in position.sources} | {
        item.file for item in items
    }


def _empty_mark(record: DocumentRecord, warnings: list[str]) -> str:
    """Пометка документа без позиций: скан, не найдены заголовки таблицы."""
    marks: list[str] = []
    if record.has_text_layer is False or record.scan_pages:
        marks.append(_SCAN_MARK)
    if any(w.startswith(f"{record.path}: ") and _NO_HEADER_MARK in w for w in warnings):
        marks.append(_NO_HEADER_MARK)
    return ", ".join(marks)


def _empty_documents(
    folder: Path, documents: list[DocumentRecord], unread: set[str], warnings: list[str]
) -> list[tuple[str, str]]:
    """Разобранные документы, которые не дали ни одной позиции."""
    if not (folder / "positions.json").is_file():
        return []
    try:
        used = _used_files(folder)
    except (OSError, ValueError):
        return []
    return [
        (record.path, _empty_mark(record, warnings))
        for record in documents
        if record.relevant
        # Здесь искались только работы: о таких файлах говорит экран «Документы».
        and not record.jobs_only
        and is_supported(record.doc_type, record.ext)
        and record.path not in unread
        and record.path not in used
    ]


def _without_llm(slug: str, report: Path) -> bool:
    """Шла ли последняя обработка без модели.

    Задание не учитывается, если отчёт извлечения новее: тендер обработали
    заново из консоли, а она заданий не оставляет.
    """
    status = latest_processing(slug)
    if status is None or NO_LLM_WARNING not in status.warnings:
        return False
    if status.finished_at is None:
        return True
    try:
        changed = datetime.fromtimestamp(report.stat().st_mtime)
    except OSError:
        return True
    return changed <= status.finished_at


def find_problems(slug: str) -> Problems:
    """Собрать сводку о документах тендера, не вошедших в перечень.

    Args:
        slug: Имя тендера.

    Returns:
        Сводка; без описи или с повреждённой описью — пустая.
    """
    folder = work_dir(slug)
    try:
        documents = load_inventory(folder / "inventory.json").documents
    except (OSError, ValueError):
        return Problems()

    extract_report = folder / "extract_report.md"
    extract = report_warnings(extract_report)
    assemble = report_warnings(folder / "assemble_report.md")
    failures = extract_reasons(extract, [record.path for record in documents])

    unread: list[tuple[str, str]] = []
    for record in documents:
        reasons = [*record_reasons(record, documents), *failures.get(record.path, [])]
        if reasons:
            unread.append((record.path, "; ".join(reasons)))

    llm: LlmState = "ok"
    if _without_llm(slug, extract_report):
        llm = "none"
    elif any(mark in text for text in [*extract, *assemble] for mark in _LLM_BROKEN):
        llm = "broken"

    return Problems(
        unread=unread,
        empty=_empty_documents(folder, documents, {path for path, _ in unread}, extract),
        copies=[
            (record.path, record.duplicate_of)
            for record in documents
            if record.duplicate_reason == "same_doc_other_format"
            and record.duplicate_of is not None
        ],
        llm=llm,
    )
