"""Работы и машины отдельными частями перечня.

Строки собираются из трёх мест: ведомости работ и таблицы машин, строки, которые чистка
узнала как работы, и работы среди оборудования. Ни одна строка не удаляется: она лежит
либо в поставке, либо в работах, либо в машинах, а похожие работы только помечаются.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from math import isclose

from tender.assemble.cleanup import (
    REASON_HEADING,
    REASON_MACHINES,
    REASON_WORK,
    REASON_WORK_VOLUME,
    clean_positions,
)
from tender.extract.base import MachineItem, WorkItem, job_unit
from tender.normalize import norm_text
from tender.review import source_place
from tender.schema import (
    KIND_LLM,
    MAYBE_REPEAT,
    QTY_MIXED,
    WORK_VOLUME,
    Category,
    Position,
    RejectedPosition,
    SourceRef,
)
from tender.sites import differ
from tender.work_words import (
    JobKind,
    is_supply_title,
    joined_name,
    looks_verbal,
    name_kind,
    names_supply_too,
    title_kind,
)

__all__ = ["JobSplit", "as_job", "clean_dismantled", "job_list", "split_jobs"]

#: Порядок частей в перечне.
_ORDER = (JobKind.BUILD, JobKind.DEMOUNT, JobKind.TEST, JobKind.MACHINE)

#: Пометки поставки, которые к работе не относятся.
_KEPT_FLAGS = frozenset({"ocr", KIND_LLM, QTY_MIXED})

#: Заголовок внутри таблицы: «Демонтажные работы», «Полы. Ведомость работ».
_HEADING_RE = re.compile(r"(?:[а-я-]+(?:ые|ие)\s+(?:и\s+)?){1,3}работы|.*ведомость\s+(?:[а-я-]+\s+){0,2}работ")

#: Заголовок поставки внутри таблицы: «Спецификация материалов». Работы над ним кончились.
_SUPPLY_HEADING_RE = re.compile(r"[\s\d.,)–—-]*(?:спецификация|ведомость|перечень)\s")

#: Единица расценки: «1 точка», «1система».
_ONE_UNIT_RE = re.compile(r"^1\s*(?=[а-яё])", re.IGNORECASE)

_WORD_RE = re.compile(r"[a-zа-я]{3,}|\d+(?:[.,х]\d+)*")
_STEM = 5

#: Доля общих слов, с которой названия работ считаются одинаковыми.
_SAME_SHARE = 0.8
_MIN_COMMON = 2

#: Сравнение сметы с ведомостью: основа слова, доля общих слов при обычном объёме и объём,
#: который случайно не совпадает.
_ROOT = 4
_SHORT_SHARE = 0.5
_RARE_AMOUNT = 20
#: Начала слов, которые о самой работе ничего не говорят: «Монтаж …», «Установка …».
_ANY_WORK = frozenset({"монт", "смон", "демо", "разб", "уста", "устр", "прок", "укла"})
_LETTERS_RE = re.compile(r"[а-я]{4,}")
_TIMES_RE = re.compile(r"(\d+)\s+(.+)")
_MEASURES = frozenset({"м", "м2", "м3", "т", "кг", "л", "км", "га"})


_ALSO_SUPPLY = "строка осталась и в материалах"


def _add_note(note: str | None, text: str) -> str:
    return f"{note}; {text}" if note else text


@dataclass(slots=True)
class JobSplit:
    """Строки, разложенные на поставку и работы.

    Attributes:
        supply: Оборудование и материалы.
        jobs: Работы и машины.
        rejected: Отброшенные строки без тех, что стали работами.
        unclear: Строки из ``supply``, вид которых правила определить не смогли.
    """

    supply: list[Position] = field(default_factory=list)
    jobs: list[Position] = field(default_factory=list)
    rejected: list[RejectedPosition] = field(default_factory=list)
    unclear: list[Position] = field(default_factory=list)


def as_job(position: Position, kind: JobKind, name: str | None = None) -> Position:
    """Копия строки как работа или машина."""
    unit, note = position.unit, position.note
    if position.unit_raw:
        unit = job_unit(position.unit_raw)
        # Незнакомую единицу разбор таблицы складывает в примечание.
        note = (note or "").removeprefix(position.unit_raw).strip(" ;") or None
    return position.model_copy(
        deep=True,
        update={
            "name": " ".join((name or position.name).split()),
            "unit": _ONE_UNIT_RE.sub("", unit) if unit else None,
            "unit_raw": None,
            "note": note,
            "category": Category.MACHINE if kind is JobKind.MACHINE else Category.WORK,
            "group": kind.value,
            "flags": [flag for flag in position.flags if flag in _KEPT_FLAGS],
            "confidence": None,
            "customer_supplied": False,
        },
    )


def _table_of(position: Position) -> tuple | None:
    source = position.sources[0] if position.sources else None
    if source is None or (source.table is None and source.sheet is None):
        return None
    return (source.file, source.sheet, source.page, source.table)


def _is_heading(position: Position) -> bool:
    """Заголовок внутри таблицы: ни количества, ни единицы, а название — вид строк под ним."""
    if position.quantity is not None or position.unit:
        return False
    text = norm_text(position.name).strip(" .:")
    if _HEADING_RE.fullmatch(text):
        return True
    return bool(_SUPPLY_HEADING_RE.match(text)) and is_supply_title(text)


def _context(position: Position, headings: dict[tuple, JobKind | None]) -> JobKind | None:
    """Вид строки по заголовку над ней или по подписи таблицы."""
    table = _table_of(position)
    if table is not None and table in headings:
        return headings[table]
    return title_kind(position.group or "") or title_kind(position.section or "")


def _in_supply_table(position: Position, headings: dict[tuple, JobKind | None]) -> bool:
    """True, когда таблица названа поставкой. Решает ближайшая подпись, которая что-то говорит."""
    table = _table_of(position)
    if table is not None and table in headings:
        return headings[table] is None
    for title in (position.group or "", position.section or ""):
        if is_supply_title(title):
            return True
        if title_kind(title) is not None:
            return False
    return False


def split_jobs(cleaned: list[Position], rejected: list[RejectedPosition]) -> JobSplit:
    """Отделить работы и машины от поставки.

    Args:
        cleaned: Строки, которые чистка оставила, в порядке документа.
        rejected: Строки, которые чистка отбросила.
    """
    split = JobSplit()
    for item in rejected:
        position = item.position
        if item.reason == REASON_MACHINES:
            split.jobs.append(as_job(position, JobKind.MACHINE))
        elif item.reason in (REASON_WORK, REASON_WORK_VOLUME) and not _is_heading(position):
            kind = _context(position, {})
            if kind in (None, JobKind.MACHINE):
                kind = name_kind(position.name) or JobKind.BUILD
            split.jobs.append(as_job(position, kind))
        else:
            split.rejected.append(item)

    headings: dict[tuple, JobKind | None] = {}
    for position in cleaned:
        if _is_heading(position):
            if (table := _table_of(position)) is not None:
                headings[table] = title_kind(position.name)
            split.rejected.append(RejectedPosition(position=position, reason=REASON_HEADING))
            continue
        context = _context(position, headings)
        name = joined_name(position.name, position.group)
        own = name_kind(name or position.name)
        if own is None and context in (None, JobKind.BUILD):
            split.supply.append(position)
            # В таблице поставки строка без слова-работы — поставка: модель о ней не спрашивается,
            # её ответ зависит от соседних строк, и материал мог бы пропасть.
            asked = context is JobKind.BUILD or looks_verbal(position.name)
            if asked and not _in_supply_table(position, headings):
                split.unclear.append(position)
            continue
        kind = own if context in (None, JobKind.BUILD) else context
        job = as_job(position, kind, name)
        if own is JobKind.BUILD and context in (None, JobKind.BUILD) and names_supply_too(position.name):
            # В названии стоит и материал: без строки в поставке его цена потерялась бы.
            job.note = _add_note(job.note, _ALSO_SUPPLY)
            split.supply.append(position)
        split.jobs.append(job)
    return split


def _work_position(work: WorkItem) -> Position:
    """Строка ведомости работ как позиция перечня."""
    kind = next((kind for kind in JobKind if kind.value == work.kind), None)
    # Раздел уточняет вид: в ведомости работ бывает раздел «Демонтажные работы».
    kind = title_kind(work.section or "") or kind
    own = name_kind(work.name)
    if kind in (None, JobKind.BUILD, JobKind.MACHINE):
        kind = own or JobKind.BUILD
    if work.code:
        # Вид работы из сметы определён по шифру расценки, название бывает названием изделия.
        kind = next((kind for kind in JobKind if kind.value == work.kind), kind)
    source = SourceRef(
        file=work.file,
        sheet=work.sheet,
        page=work.page,
        table=work.table,
        row=work.row,
        snippet=work.snippet,
    )
    position = Position(
        site=work.site,
        name=work.name,
        unit=work.unit,
        quantity=work.quantity,
        section=work.section,
        note=_add_note(work.note, f"количества в ячейке: {work.mixed}") if work.mixed else work.note,
        flags=[QTY_MIXED] if work.mixed else [],
        sources=[source] if work.file else [],
    )
    return as_job(position, kind)


def _machine_position(machine: MachineItem) -> Position:
    """Строка таблицы машин как позиция перечня."""
    source = SourceRef(
        file=machine.file, sheet=machine.sheet, page=machine.page, table=machine.table, row=machine.row, snippet=machine.snippet
    )
    position = Position(
        name=machine.name,
        mark=machine.mark,
        unit=machine.unit,
        quantity=machine.quantity,
        note=machine.purpose,
        site=machine.site,
        sources=[source, *machine.extra_sources] if machine.file else [],
    )
    return as_job(position, JobKind.MACHINE)


def _words(position: Position) -> frozenset[str]:
    text = norm_text(f"{position.name} {position.mark or ''}")
    return frozenset(word if word[0].isdigit() else word[:_STEM] for word in _WORD_RE.findall(text))


def _fold_plain(jobs: list[Position]) -> list[Position]:
    """Сложить упоминания без количества, которые повторяются в одном документе слово в слово."""
    seen: dict[tuple, Position] = {}
    result: list[Position] = []
    for job in jobs:
        key = (norm_text(job.name), norm_text(job.mark or ""), job.group, job.site, job.sources[0].file if job.sources else "")
        if job.quantity is None and key in seen:
            seen[key].sources.extend(job.sources)
            continue
        if job.quantity is None:
            seen[key] = job
        result.append(job)
    return result


def _mark_repeats(jobs: list[Position], estimates: set[str]) -> None:
    """Пометить работы, похожие на работу другого документа, и написать, где она стоит.

    Пары «смета и другой документ» здесь пропускаются: см. :func:`_mark_estimate_repeats`.
    """
    priced = [bool(job.sources) and job.sources[0].file in estimates for job in jobs]
    by_word: dict[str, list[int]] = defaultdict(list)
    words = [_words(job) for job in jobs]
    for number, job in enumerate(jobs):
        common: dict[int, int] = defaultdict(int)
        for word in words[number]:
            for other in by_word[word]:
                common[other] += 1
        twin = next(
            (
                jobs[other]
                for other in sorted(common)
                if priced[number] == priced[other] and _is_repeat(job, jobs[other], words[number], words[other])
            ),
            None,
        )
        if twin is not None:
            job.flags.append(MAYBE_REPEAT)
            place = source_place(twin.sources[0])
            job.note = _add_note(job.note, f"похожая строка: {place}")
        for word in words[number]:
            by_word[word].append(number)


def _base_amount(job: Position) -> tuple[float, str] | None:
    """Количество в простых единицах: «3,5 × 100 м» — это 350 м.

    Штучные единицы («шт», «кабель», «испытание») считаются одной: в ведомости и в смете
    одну и ту же работу меряют разными словами.
    """
    if not job.quantity:
        return None
    match = _TIMES_RE.fullmatch(job.unit or "")
    times, unit = (int(match[1]), match[2]) if match else (1, job.unit or "")
    return job.quantity * times, unit if unit in _MEASURES else ""


def _in_estimate_too(job: Position, other: Position) -> bool:
    """Похожа ли работа сметы на работу из другого документа.

    Название расценки в смете своё, поэтому сходства слов мало: должен совпасть и объём.
    """
    if job.group != other.group or not other.sources or differ(job.site, other.site):
        return False
    ours, theirs = _base_amount(job), _base_amount(other)
    if ours is None or theirs is None or ours[1] != theirs[1] or not isclose(ours[0], theirs[0], rel_tol=0.01):
        return False
    first = _first_root(job)
    if first == _first_root(other) and first not in _ANY_WORK and name_kind(job.name) is not None:
        return True  # «Фазировка линии» и «Фазировка кабеля»: первое слово и есть работа
    words, others = _roots(job), _roots(other)
    common = len(words & others)
    if common < _MIN_COMMON:
        return False
    # Объём вроде 62,4 м3 случайно не совпадает, а «2 шт» встречается на каждом шагу.
    rare = ours[0] >= _RARE_AMOUNT or ours[0] != int(ours[0])
    return rare or common >= _SHORT_SHARE * min(len(words), len(others))


def _roots(position: Position) -> frozenset[str]:
    return frozenset(word[:_ROOT] for word in _LETTERS_RE.findall(norm_text(position.name)))


def _first_root(position: Position) -> str:
    match = _LETTERS_RE.search(norm_text(position.name))
    return match[0][:_ROOT] if match else ""


def _likeness(job: Position, other: Position) -> tuple[bool, float]:
    """Насколько похожи названия: совпало ли первое слово и какая доля слов общая."""
    words, others = _roots(job), _roots(other)
    share = len(words & others) / max(len(words | others), 1)
    return _first_root(job) == _first_root(other), share


def _mark_estimate_repeats(jobs: list[Position], estimates: set[str]) -> None:
    """Пометить работы сметы, которые уже стоят в ведомости или другом документе."""
    rest = [job for job in jobs if job.sources and job.sources[0].file not in estimates]
    for job in jobs:
        if not job.sources or job.sources[0].file not in estimates or MAYBE_REPEAT in job.flags:
            continue
        words = _words(job)
        twins = [
            other for other in rest if _in_estimate_too(job, other) or _is_repeat(job, other, words, _words(other))
        ]
        if twins:
            twin = max(twins, key=lambda other: _likeness(job, other))
            job.flags.append(MAYBE_REPEAT)
            job.note = _add_note(job.note, f"похожая строка: {twin.name}, {source_place(twin.sources[0])}")


def _is_repeat(job: Position, other: Position, words: frozenset[str], others: frozenset[str]) -> bool:
    if job.group != other.group or not job.sources or not other.sources:
        return False
    if differ(job.site, other.site):
        return False
    if job.sources[0].file == other.sources[0].file:
        return False
    if None not in (job.unit, other.unit) and job.unit != other.unit:
        return False
    numbers = {word for word in words if word[0].isdigit()}
    if numbers != {word for word in others if word[0].isdigit()}:
        return False
    common = len(words & others)
    return common >= min(_MIN_COMMON, len(words)) and common >= _SAME_SHARE * max(len(words), len(others))


def clean_dismantled(dismantled: list[Position], rejected: list[RejectedPosition]) -> list[Position]:
    """Демонтируемое оборудование без подписей чертежа и заголовков: они уходят в ``rejected``."""
    kept, dropped = clean_positions(dismantled)
    works = [item.position for item in dropped if item.reason in (REASON_WORK, REASON_WORK_VOLUME)]
    rejected.extend(item for item in dropped if item.reason not in (REASON_WORK, REASON_WORK_VOLUME))
    return [*kept, *works]


def job_list(
    found: Iterable[Position],
    works: list[WorkItem],
    machines: list[MachineItem],
    dismantled: list[Position],
) -> list[Position]:
    """Работы и машины перечня по видам, внутри вида — в порядке документов.

    Args:
        found: Работы и машины из :func:`split_jobs`.
        works: Строки ведомостей работ.
        machines: Строки таблиц машин.
        dismantled: Демонтируемое оборудование: его демонтаж — тоже работа.
    """
    jobs = [
        *map(_work_position, works),
        *(as_job(position, JobKind.DEMOUNT) for position in dismantled),
        *found,
        *map(_machine_position, machines),
    ]
    jobs = _fold_plain(jobs)
    order = {kind.value: number for number, kind in enumerate(_ORDER)}
    jobs.sort(key=lambda job: order[job.group])
    estimates = {work.file for work in works if work.code}
    _mark_repeats(jobs, estimates)
    _mark_estimate_repeats(jobs, estimates)
    return jobs
