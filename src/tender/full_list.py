"""Полный перечень: каждая прочитанная строка документов и что с ней стало.

Сборка объединяет повторы и отсеивает лишнее, поэтому нужная строка иногда пропадает.
Здесь не пропадает ничего: строка либо стоит в перечне, либо рядом с ней написана
причина. Модуль ничего не извлекает и не меняет, он сводит вместе то, что уже
сохранила обработка: прочитанные строки, перечень, «Не вошло» и «Не разобрано».
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from pydantic import TypeAdapter
from rapidfuzz import fuzz

from tender.edits import Edits, RowEdit, applied, open_edits
from tender.extract.base import _SNIPPET_LIMIT, LeftRow, job_unit
from tender.leftovers import LeftItem, LeftView, row_place, view_leftovers
from tender.normalize import norm_text
from tender.pdf.quantity_rows import is_amount, is_unit
from tender.review import first_source, name_with_mark, source_place
from tender.schema import NodeDetail, Position, RejectedPosition, SourceRef, is_supply, load_positions

__all__ = ["FullRow", "State", "full_positions", "full_rows", "left_position", "load_full_rows"]

_READ_NAME = "positions.json"
_REJECTED = TypeAdapter(list[RejectedPosition])
_NODES = TypeAdapter(list[NodeDetail])


class State(str, Enum):
    """Что стало со строкой документа."""

    LISTED = "В перечне"
    JOB = "В работах и машинах"
    JOINED = "Объединена"
    DROPPED = "Отсеяна"
    UNREAD = "Не разобрана"


@dataclass(slots=True)
class FullRow:
    """Строка полного перечня.

    Attributes:
        position: Строка с её количеством и местом в документах.
        state: Что с ней стало.
        reason: Почему она не стоит в перечне отдельной строкой. У строк перечня пусто,
            кроме работы, в которой учтены соседние строки: там текст её собственной строки.
        places: Все места, где встретилась неразобранная строка.
        origin: Где лежит строка, которую можно вернуть в перечень: ``file`` и номер в
            ``rejected.json``, ``edit`` и номер в собранном перечне, ``added`` и номер
            добавленной строки. ``None`` — возвращать нечего.
    """

    position: Position
    state: State
    reason: str = ""
    places: list[str] = field(default_factory=list)
    origin: tuple[str, int] | None = None

    @property
    def place(self) -> str:
        """Место строки в документах."""
        return "; ".join(self.places) or source_place(first_source(self.position))


#: Сходство названий, при котором строка работ получилась из прочитанной.
_SAME_NAME = 90

#: Строка документа: файл, лист, страница, таблица и номер строки.
_Place = tuple[str, str | None, int | None, int | None, int | None]


def _place(source: SourceRef) -> _Place:
    return (source.file, source.sheet, source.page, source.table, source.row)


def _amount(position: Position) -> str:
    """Количество с единицей или пустая строка."""
    if position.quantity is None:
        return ""
    return f"{position.quantity:g} {position.unit or ''}".strip().replace(".", ",")


def _name_key(position: Position) -> str:
    return norm_text(name_with_mark(position))


class _Pool:
    """Строки, среди которых ищется продолжение прочитанной строки; каждая занимается один раз."""

    def __init__(self, positions: Iterable[Position]) -> None:
        self.positions = list(positions)
        self.free = set(range(len(self.positions)))
        self._first: dict[_Place, list[int]] = defaultdict(list)
        self._any: dict[_Place, list[int]] = defaultdict(list)
        for number, position in enumerate(self.positions):
            for order, source in enumerate(position.sources):
                if order == 0:
                    self._first[_place(source)].append(number)
                self._any[_place(source)].append(number)

    def take(self, read: Position, *, exact: bool, likeness: float = 0) -> int | None:
        """Занять строку, которая начинается с того же места документа.

        Args:
            read: Прочитанная строка.
            exact: Название должно совпасть целиком: из одной ячейки бывает несколько позиций.
            likeness: Наименьшее сходство названий, от 0 до 100.
        """
        found = [
            number
            for number in self._around(read, self._first)
            if number in self.free and self._likeness(read, number) >= likeness
        ]
        if exact:
            name = _name_key(read)
            found = [number for number in found if _name_key(self.positions[number]) == name]
        if not found:
            return None
        best = self._closest(read, found)
        self.free.discard(best)
        return best

    def holder(self, read: Position) -> int | None:
        """Строка, среди источников которой есть это место."""
        found = self._around(read, self._any)
        return self._closest(read, found) if found else None

    def namesake(self, read: Position) -> int | None:
        """Строка с тем же названием, возможно дополненным, среди источников которой есть это место."""
        number = self.holder(read)
        return number if number is not None and self._likeness(read, number) >= _SAME_NAME else None

    def _around(self, read: Position, index: dict[_Place, list[int]]) -> list[int]:
        found = [number for source in read.sources for number in index.get(_place(source), ())]
        return list(dict.fromkeys(found))

    def _same_amount(self, read: Position, number: int) -> bool:
        return self.positions[number].quantity == read.quantity

    def _closest(self, read: Position, numbers: list[int]) -> int:
        return max(
            numbers, key=lambda number: (self._likeness(read, number), self._same_amount(read, number))
        )

    def _likeness(self, read: Position, number: int) -> float:
        return fuzz.token_set_ratio(_name_key(read), _name_key(self.positions[number]))


def _joined_reason(read: Position, holder: FullRow, sites: _Sites | None) -> str:
    """В какой строке перечня учтена эта, отличается ли там количество и ясен ли объект."""
    main = holder.position
    text = f"Учтена в строке «{name_with_mark(main)}»"
    if holder.state is State.DROPPED:
        return f"{text}, которую удалили вы"
    unclear = "" if sites is None else sites.doubt(read, main)
    if read.quantity is None and read.sources and _name_key(read) == _name_key(main):
        # Название бывает общим на всю таблицу, тогда строку отличает только её текст.
        cells = (read.sources[0].snippet or "").split(" | ")
        own = _own_text(read.sources[0], read.name)
        common = any(norm_text(cell) == norm_text(read.name) for cell in cells)
        return (f"{text}. Текст этой: {own}" if common and own else text) + unclear
    ours, theirs = _amount(read), _amount(main)
    if theirs and ours != theirs:
        text += f", там {theirs}"
    return text + unclear


class _Sites:
    """Объекты прочитанных строк; нужны, когда объектов в тендере несколько или это не ясно."""

    def __init__(self, read: list[Position]) -> None:
        self._several = any(position.site for position in read)
        self._written = {
            _place(source): position.site_written for position in read for source in position.sources[:1]
        }
        self._by_place = {_place(source): position.site for position in read for source in position.sources[:1]}

    def doubt(self, read: Position, main: Position) -> str:
        """Предупреждение, если строки объединены, а объект одной из них не назван или записан иначе."""
        # В перечне объект мог достаться строке от повтора, поэтому берётся её собственный.
        own = self._by_place.get(_place(main.sources[0]), main.site) if main.sources else main.site
        place = source_place(first_source(main))
        written = self._written.get(_place(main.sources[0])) if main.sources else None
        if read.site_written and written and read.site_written != written:
            return (
                f". Место той строки: {place}. Объект там записан «{written}», а здесь "
                f"«{read.site_written}»: если это разные объекты, строка не повтор"
            )
        if not self._several or (read.site and own):
            return ""
        which = "той строки" if read.site else "этой строки"
        return f". Место той строки: {place}. Объект {which} не ясен, проверьте, повтор ли это"


def _own_text(source: SourceRef, name: str) -> str:
    """Текст строки документа без ячеек, которые повторяют общее название."""
    common = norm_text(name)
    cells = [cell.strip() for cell in (source.snippet or "").split(" | ")]
    return " | ".join(cell for cell in cells if cell and norm_text(cell) != common)


def _folded_rows(listed: list[FullRow]) -> list[FullRow]:
    """Строки, которые сборка сложила в одну работу или машину из-за одинакового названия.

    Название бывает общим на всю таблицу, а сами строки разные, поэтому каждая
    показана своим текстом. Их места стоят в источниках работы после первого.
    """
    rows: list[FullRow] = []
    for holder in listed:
        job = holder.position
        places = {_place(source): source for source in job.sources}
        if is_supply(job) or len(places) < 2:
            continue
        name = name_with_mark(job)
        first, *others = places.values()
        for source in others:
            text = _own_text(source, job.name) or name
            position = Position(name=text)
            if len(source.snippet or "") < _SNIPPET_LIMIT:
                # У обрезанного текста последнее число могло потерять цифры, его не разбираем.
                position = left_position(LeftRow(text=text, reason="", file=source.file))
            position.sources = [source]
            reason = f"Сложена с другими строками, у них одно общее название «{name}»"
            if holder.state is State.DROPPED:
                reason += ", эту работу удалили вы"
            rows.append(FullRow(position, State.JOINED, reason))
        if holder.state is State.JOB:
            own = _own_text(first, job.name)
            holder.reason = f"Строк с этим названием: {len(places)}, остальные стоят отдельно" + (
                f". Текст этой: {own}" if own else ""
            )
    return rows


def left_position(row: LeftRow) -> Position:
    """Неразобранная строка таблицы как позиция: название, единица и количество.

    Графы узнаются по виду ячеек. Если количество не нашлось, в названии остаётся
    весь текст строки.
    """
    cells = [cell.strip() for cell in row.text.split(" | ")]
    source = SourceRef(
        file=row.file, sheet=row.sheet, page=row.page, table=row.table, row=row.row, snippet=row.text
    )
    if len(cells) > 1 and re.fullmatch(r"[\d.\s]+", cells[0]):
        cells = cells[1:]
    for index in range(1, len(cells)):
        if not is_unit(cells[index]):
            continue
        near = [number for number in (index + 1, index - 1) if 0 < number < len(cells)]
        amount = next((number for number in near if is_amount(cells[number])), None)
        if amount is None:
            continue
        quantity, unit = _first_pair(cells[amount], cells[index])
        name = " ".join(cells[: min(index, amount)])
        return Position(name=name, unit=unit, quantity=quantity, sources=[source])
    return Position(name=" ".join(cells), sources=[source])


def _first_pair(amounts: str, units: str) -> tuple[float | None, str | None]:
    """Количество и единица; в записи через дробь берётся первое число: «- / 19» — это 19."""
    names = units.split("/")
    for index, part in enumerate(amounts.split("/")):
        if match := re.search(r"\d[\d\s]*(?:[.,]\d+)?", part):
            number = float(re.sub(r"\s", "", match.group()).replace(",", "."))
            return number, job_unit(names[index] if index < len(names) else names[0])
    return None, job_unit(names[0])


def _left_rows(left: LeftView) -> list[FullRow]:
    """Неразобранные строки: сначала похожие на поставку."""

    def rows(items: list[LeftItem], extra: str) -> list[FullRow]:
        return [
            FullRow(
                position=left_position(item.row),
                state=State.UNREAD,
                reason="; ".join(filter(None, [item.row.reason[:1].upper() + item.row.reason[1:], extra])),
                places=item.places or [row_place(item.row)],
            )
            for item in items
        ]

    return [
        *rows(left.check, ""),
        *rows(left.known, "похожая строка прочитана в другом месте"),
        *rows(left.other, "похоже, это не поставка"),
    ]


_DELETED = "Удалена вами"


def _listed(position: Position, row: RowEdit | None) -> FullRow:
    """Строка перечня с правкой пользователя."""
    if row is not None and row.deleted:
        return FullRow(position, State.DROPPED, _DELETED, origin=("edit", row.index))
    current = applied(position, row) if row is not None else position
    return FullRow(current, State.LISTED if is_supply(current) else State.JOB)


def full_rows(
    read: list[Position],
    result: list[Position],
    rejected: list[RejectedPosition],
    details: list[NodeDetail],
    left: LeftView | None = None,
    edits: Edits | None = None,
) -> list[FullRow]:
    """Свести все прочитанные строки в один список по порядку документов.

    Строки перечня, работы и машины стоят здесь все до одной, даже если прочитанная
    строка для них не нашлась.

    Args:
        read: Строки, прочитанные из документов, до сборки.
        result: Собранный перечень вместе с работами и машинами.
        rejected: Строки из «Не вошло в перечень».
        details: Состав узлов, свёрнутых в одну строку перечня.
        left: «Не разобрано»; ``None``, если тендер обработан до появления учёта.
        edits: Правки пользователя к ``result``.
    """
    by_index = {row.index: row for row in edits.rows} if edits else {}
    added = edits.added if edits else []
    returned = [(item.origin or item.plain()).model_dump_json() for item in added]

    listed = [_listed(position, by_index.get(number)) for number, position in enumerate(result)]
    supply = [number for number, position in enumerate(result) if is_supply(position)]
    in_supply = _Pool(result[number] for number in supply)
    jobs = [number for number, position in enumerate(result) if not is_supply(position)]
    in_jobs = _Pool(result[number] for number in jobs)
    in_nodes = _Pool(detail.position for detail in details)
    dropped = _Pool(item.position for item in rejected)

    sites = _Sites(read) if any(position.site or position.site_written for position in read) else None
    folded = _folded_rows(listed)
    shown = {_place(source) for row in folded for source in row.position.sources}

    # Сначала точные пары: иначе похожая строка заняла бы чужое место.
    rest: list[Position] = []
    rows: list[FullRow] = []
    for position in read:
        if in_supply.take(position, exact=True) is None and dropped.take(position, exact=True) is None:
            rest.append(position)
    for position in rest:
        if (number := in_nodes.take(position, exact=True)) is not None:
            node = details[number].node
            rows.append(FullRow(position, State.JOINED, f"Деталь узла «{node}», он стоит в перечне одной строкой"))
        elif in_supply.take(position, exact=False) is not None:
            continue
        elif (number := in_supply.holder(position)) is not None:
            reason = _joined_reason(position, listed[supply[number]], sites)
            rows.append(FullRow(position, State.JOINED, reason))
        elif in_jobs.take(position, exact=False, likeness=_SAME_NAME) is not None:
            continue
        elif (number := in_jobs.namesake(position)) is not None:
            if not any(_place(source) in shown for source in position.sources):
                rows.append(FullRow(position, State.JOINED, _joined_reason(position, listed[jobs[number]], sites)))
        else:
            rows.append(FullRow(position, State.DROPPED, "Пропала при сборке, причина не записана"))

    for number, item in enumerate(rejected):
        key = item.position.model_dump_json()
        if key in returned:
            # Вернувшаяся строка стоит ниже, среди добавленных.
            returned.remove(key)
            continue
        reason = item.reason[:1].upper() + item.reason[1:]
        rows.append(FullRow(item.position, State.DROPPED, reason, origin=("file", number)))
    rows += listed
    rows += folded
    for number, item in enumerate(added):
        position = item.plain()
        if item.deleted:
            rows.append(FullRow(position, State.DROPPED, _DELETED, origin=("added", number)))
        else:
            rows.append(_listed(position, None))
    if left is not None:
        rows += _left_rows(left)
    return _in_order(rows, read)


def _in_order(rows: list[FullRow], read: list[Position]) -> list[FullRow]:
    """Порядок документов: файл, лист, страница, таблица, строка; без источника — в конце."""
    files: dict[str, int] = {}
    sheets: dict[tuple[str, str | None], int] = {}
    last = float("inf")
    for position in [*read, *(row.position for row in rows)]:
        for source in position.sources[:1]:
            files.setdefault(source.file, len(files))
            sheets.setdefault((source.file, source.sheet), len(sheets))

    def key(row: FullRow) -> tuple:
        source = first_source(row.position)
        if source is None:
            return (last, 0, 0, 0, 0)
        # У строки листа без прочитанной таблицы номера таблицы нет: она стоит под таблицами листа.
        return (
            files[source.file],
            sheets[source.file, source.sheet],
            source.page or 0,
            last if source.table is None else source.table,
            last if source.row is None else source.row,
        )

    return sorted(rows, key=key)


def _read_list(path: Path, adapter: TypeAdapter) -> list:
    return adapter.validate_json(path.read_bytes()) if path.is_file() else []


def load_full_rows(folder: str | Path) -> list[FullRow]:
    """Полный перечень тендера из рабочей папки, с правками пользователя.

    Правки к прежней сборке не учитываются, как и на остальных экранах.
    """
    work = Path(folder)
    result, edits, stale = open_edits(work)
    read = work / _READ_NAME
    return full_rows(
        load_positions(read).positions if read.is_file() else [],
        result,
        _read_list(work / "rejected.json", _REJECTED),
        _read_list(work / "node_details.json", _NODES),
        view_leftovers(work),
        None if stale else edits,
    )


def full_positions(rows: list[FullRow]) -> list[Position]:
    """Строки для сверки с книгой: в ней работы стоят среди материалов, поэтому вид строки не важен."""
    return [
        row.position if is_supply(row.position) else row.position.model_copy(update={"category": None})
        for row in rows
    ]
