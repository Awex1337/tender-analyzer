"""Работы и машины из таблиц PDF: ведомости работ, программы испытаний, потребность в машинах.

Разбор спецификаций такие таблицы пропускает: поставки в них нет. Здесь их строки
читаются теми же правилами, но становятся работами и машинами, а не позициями.
"""

from __future__ import annotations

import re
from itertools import groupby
from typing import Any

from tender.extract.base import ExtractResult, LeftRow, MachineItem, WorkItem, job_unit
from tender.pdf.clean import compact
from tender.pdf.quantity_rows import is_amount, is_unit
from tender.pdf.spec_pages import is_continued
from tender.pdf.table import RawTable
from tender.schema import Position
from tender.work_words import JobKind, is_priced_work, joined_name, name_kind, title_kind

__all__ = ["JobTables", "add_jobs", "take_left_jobs"]

#: Доля строк, названных работой, начиная с которой остальные строки ведомости — материалы.
_NAMED_SHARE = 0.4

_NUMBER_CELL_RE = re.compile(r"[\d.\s]+")
_NUMBER_RE = re.compile(r"\d[\d\s]*(?:[.,]\d+)?")


def _work(position: Position, kind: JobKind | None) -> WorkItem:
    source = position.sources[0]
    return WorkItem(
        name=joined_name(position.name, position.group) or position.name,
        unit=job_unit(position.unit_raw) or position.unit,
        quantity=position.quantity,
        file=source.file,
        page=source.page,
        table=source.table,
        row=source.row,
        section=position.group,
        site=position.site,
        kind=kind.value if kind else None,
        snippet=source.snippet,
    )


def _machine(position: Position) -> MachineItem:
    source = position.sources[0]
    return MachineItem(
        name=position.name,
        mark=position.mark or position.gost,
        quantity=position.quantity,
        purpose=position.note,
        file=source.file,
        page=source.page,
        table=source.table,
        row=source.row,
        snippet=source.snippet,
        site=position.site,
    )


def _takes(names: list[str], kind: JobKind | None) -> list[bool]:
    """Какие строки таблицы — работы или машины.

    В ведомости объёмов работ под работой часто стоят её материалы. Если большинство строк
    названо работой, остальные считаются материалами. Если нет, ведомость составлена по
    расценкам («Ящик, устанавливаемый на стене»), и работы — все её строки.
    """
    named = [name_kind(name) is not None for name in names]
    if kind is None:
        return named
    if kind is not JobKind.BUILD or sum(named) < len(named) * _NAMED_SHARE:
        return [True] * len(names)
    return [own or is_priced_work(name) for own, name in zip(named, names)]


def add_jobs(result: ExtractResult, positions: list[Any], kind: JobKind | None) -> set[int]:
    """Дописать строки таблицы в работы или машины документа.

    Args:
        result: Результат документа.
        positions: Строки таблицы, прочитанные как позиции.
        kind: Вид таблицы; ``None`` — берутся только строки, названные работой.

    Returns:
        Номера взятых строк таблицы.
    """
    # Без количества и единицы стоит заголовок внутри таблицы.
    rows = [p for p in positions if p.quantity is not None or p.unit]
    names = [joined_name(p.name, p.group) or p.name for p in rows]
    used: set[int] = set()
    for position, taken in zip(rows, _takes(names, kind)):
        if not taken:
            continue
        if kind is JobKind.MACHINE:
            result.machines.append(_machine(position))
        else:
            result.works.append(_work(position, kind))
        used.add(position.sources[0].row)
    return used


def _left_work(row: LeftRow, kind: JobKind | None) -> WorkItem | None:
    """Работа из строки листа, у которой не нашлось шапки: ячейки узнаются по виду."""
    cells = row.text.split(" | ")
    if len(cells) > 1 and _NUMBER_CELL_RE.fullmatch(cells[0].strip()):
        cells = cells[1:]
    unit = next((i for i, cell in enumerate(cells) if i and is_unit(cell)), None)
    if unit is None or unit + 1 >= len(cells) or not is_amount(cells[unit + 1]):
        return None
    name = " ".join(cells[:unit]).strip()
    amounts = [part.strip() for part in cells[unit + 1].split("/")]
    units = [part.strip() for part in cells[unit].split("/")]
    number = next((i for i, text in enumerate(amounts) if any(c.isdigit() for c in text)), 0)
    quantity = _NUMBER_RE.search(amounts[number])
    if quantity is None or not any(char.isalpha() for char in name):
        return None
    return WorkItem(
        name=name,
        unit=job_unit(units[number] if number < len(units) else units[0]),
        quantity=float(re.sub(r"\s", "", quantity.group()).replace(",", ".")),
        file=row.file,
        page=row.page,
        section=row.table_title or None,
        kind=kind.value if kind else None,
        snippet=row.text,
    )


def take_left_jobs(result: ExtractResult) -> None:
    """Перенести в работы строки таблиц без шапки, которые остались неразобранными.

    Строка, из которой работа не получилась, остаётся в «Не разобрано».
    """
    kept: list[LeftRow] = []
    for title, group in groupby(result.leftovers.rows, key=lambda row: row.table_title):
        rows = list(group)
        kind = title_kind(title)
        works = [_left_work(row, kind) if row.table is None and row.row is None else None for row in rows]
        found = [work.name for work in works if work is not None]
        # Марку и назначение машины без шапки не отличить, такие строки остаются как есть.
        takes = iter([False] * len(found) if kind is JobKind.MACHINE else _takes(found, kind))
        for row, work in zip(rows, works):
            if work is not None and next(takes):
                result.works.append(work)
            else:
                kept.append(row)
    result.leftovers.rows = kept


class JobTables:
    """Узнаёт таблицы работ и машин одного документа; таблицы передаются по порядку.

    Подпись стоит только на первой странице таблицы, поэтому таблица с той же шапкой и
    без своей подписи на следующей странице считается продолжением.
    """

    def __init__(self) -> None:
        self._header: list[str] = []
        self._page = 0
        self._kind: JobKind | None = None

    def kind(self, table: RawTable) -> JobKind | None:
        """Вид строк таблицы или ``None``, если это не работы и не машины."""
        header = [compact(cell) for cell in table.header]
        kind = title_kind(table.caption)
        if kind is None and is_continued(table, self._header, self._page):
            kind = self._kind
        self._header, self._page, self._kind = header, table.page, kind
        return kind
