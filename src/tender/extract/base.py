"""Базовые модели разбора документов пакета тендера.

Здесь описываются «трудные» ячейки (текст, который не удалось разобрать на
позиции), работы ВОР и общий результат разбора документа.
"""

from __future__ import annotations

import re

from pydantic import BaseModel, Field
from rapidfuzz import fuzz

from tender.extract.vor_formula import fix_unit
from tender.normalize import norm_text
from tender.schema import Position, SourceRef

__all__ = [
    "ExtractResult",
    "HardCell",
    "LeftGap",
    "LeftRow",
    "LeftSheet",
    "Leftovers",
    "MachineItem",
    "WorkItem",
    "job_unit",
    "name_similarity",
    "snippet",
]

# Максимальная длина сниппета в ``SourceRef``.
_SNIPPET_LIMIT = 300


class HardCell(BaseModel):
    """Ячейка документа, текст которой не удалось разобрать на позиции."""

    cell_id: str
    text: str
    file: str = ""
    sheet: str | None = None
    table: int | None = None
    section: str | None = None
    site: str | None = None
    site_written: str | None = None
    work_name: str | None = None
    row: int | None = None


class WorkItem(BaseModel):
    """Строка ведомости объёмов работ (без привязки к конкретному материалу).

    ``kind`` — вид работы по подписи таблицы: значение :class:`~tender.work_words.JobKind`.
    ``mixed`` — текст ячейки с несколькими количествами, которые не удалось разделить.
    ``code`` — шифр расценки; он есть только у работ из сметы, и вид такой работы уже определён.
    """

    name: str
    unit: str | None = None
    quantity: float | None = None
    file: str = ""
    sheet: str | None = None
    section: str | None = None
    site: str | None = None
    site_written: str | None = None
    row: int | None = None
    page: int | None = None
    table: int | None = None
    kind: str | None = None
    snippet: str | None = None
    mixed: str | None = None
    code: str | None = None
    note: str | None = None
    materials_ref: list[int] = Field(default_factory=list)


class MachineItem(BaseModel):
    """Строка таблицы машин и механизмов (не поставка, а привлечённая техника)."""

    name: str
    mark: str | None = None
    quantity: float | None = None
    unit: str | None = None
    purpose: str | None = None
    file: str = ""
    sheet: str | None = None
    page: int | None = None
    table: int | None = None
    row: int | None = None
    snippet: str | None = None
    #: Другие строки той же машины для проверки неполного итога сметы.
    extra_sources: list[SourceRef] = Field(default_factory=list)
    site: str | None = None
    site_written: str | None = None


class LeftRow(BaseModel):
    """Строка таблицы с количеством, которая не попала ни в перечень, ни в «Не вошло».

    Attributes:
        text: Ячейки строки через « | ».
        reason: Почему строка осталась неразобранной.
        table_title: Подпись таблицы, если она известна.
        table_read: False, когда таблица не прочитана целиком.
        supply: False, когда строка явно не о поставке: работа, демонтаж, машины.
    """

    text: str
    reason: str
    file: str = ""
    sheet: str | None = None
    page: int | None = None
    table: int | None = None
    row: int | None = None
    table_title: str = ""
    table_read: bool = True
    supply: bool = True


class LeftGap(BaseModel):
    """Пропуск в нумерации позиций: номера, которых нет ни в одной строке документа."""

    missing: list[str]
    after: str = ""
    before: str = ""
    file: str = ""
    page: int | None = None
    table: int | None = None


class LeftSheet(BaseModel):
    """Лист, на котором таблица, похоже, есть, а программа не прочла на нём ничего."""

    file: str
    page: int | None = None
    sheet: str | None = None
    reason: str


class Leftovers(BaseModel):
    """«Не разобрано»: что программа видит в таблицах, но прочитать не смогла."""

    rows: list[LeftRow] = Field(default_factory=list)
    sheets: list[LeftSheet] = Field(default_factory=list)
    gaps: list[LeftGap] = Field(default_factory=list)

    def add(self, other: Leftovers) -> None:
        """Дописать неразобранное другого документа."""
        self.rows.extend(other.rows)
        self.gaps.extend(other.gaps)
        self.sheets.extend(other.sheets)


class ExtractResult(BaseModel):
    """Результат разбора одного документа пакета тендера."""

    positions: list[Position] = Field(default_factory=list)
    hard_cells: list[HardCell] = Field(default_factory=list)
    works: list[WorkItem] = Field(default_factory=list)
    machines: list[MachineItem] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    # Демонтируемое оборудование: не поставка, а разбор существующего.
    dismantled: list[Position] = Field(default_factory=list)
    # Счётчики разбора; отсутствующий ключ считается нулём.
    stats: dict[str, int] = Field(default_factory=dict)
    # Строки таблиц, которые не стали ни позицией, ни работой, ни машиной.
    leftovers: Leftovers = Field(default_factory=Leftovers)


_UNIT_COUNT_RE = re.compile(r"(\d[\d ]*)\s*([^\W\d].*)")


def job_unit(raw: str | None) -> str | None:
    """Единица работы с множителем: «100 шт.» — это не «шт», иначе цена ошибётся в сто раз.

    «1 точка» и «точка» — одно и то же.
    """
    # Верхний индекс Word и PDF отрывает пробелом: «м 3».
    text = re.sub(r"(?<=м)\s+(?=[23](?!\d))", "", " ".join((raw or "").split())).strip(" .")
    match = _UNIT_COUNT_RE.fullmatch(text)
    if match is None:
        return fix_unit(text) or None
    count = match.group(1).replace(" ", "")
    first, _, rest = match.group(2).partition(" ")
    unit = " ".join(part for part in (fix_unit(first), rest) if part)
    return unit if count == "1" else f"{count} {unit}"


def snippet(text: str) -> str:
    """Обрезанный по краям текст не длиннее 300 символов."""
    return text.strip()[:_SNIPPET_LIMIT]


#: Длина основы слова при сравнении наименования с текстом: окончания падежей
#: («комплект» / «комплекта») не должны мешать сравнению.
_STEM = 4



def _stems(text: str) -> str:
    """Текст для сравнения: нормализован, буквенные слова обрезаны до основы."""
    tokens = []
    for token in norm_text(text).split():
        token = token.strip(".,;:()«»\"'")
        if not token:
            continue
        tokens.append(token[:_STEM] if token.isalpha() else token)
    return " ".join(tokens)


def name_similarity(name: str, text: str) -> float:
    """Сходство наименования с исходным текстом, 0–100, без учёта окончаний слов.

    Модель часто ставит слова в именительный падеж («Комплект ЗИП» при тексте
    «поставку комплекта ЗИП»), поэтому буквенные слова сравниваются по первым
    четырём буквам; числа и марки — целиком. Сравнение — ``fuzz.token_set_ratio``.
    """
    return fuzz.token_set_ratio(_stems(name), _stems(text))
