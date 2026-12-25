"""«Не разобрано» для показа: что проверить, что уже есть в перечне, что не поставка.

Извлечение записывает в ``leftovers.json`` всё, чего не смогло прочитать. Одна и та же
ведомость часто повторяется в нескольких томах, поэтому потерянная в одном томе строка
обычно уже прочитана в другом. Здесь такие строки отделены, а повторы сложены.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import TypeAdapter

from tender.edits import Edits, final_positions, open_edits
from tender.extract.base import LeftGap, LeftRow, Leftovers
from tender.normalize import norm_text, numeric_tokens
from tender.pdf.row_split import has_quantity
from tender.review import name_with_mark
from tender.schema import ESTIMATE_SUPPLY, Position, RejectedPosition, SourceRef

__all__ = [
    "LEFTOVERS_NAME",
    "LeftItem",
    "LeftSheetView",
    "LeftView",
    "gap_place",
    "load_leftovers",
    "plain_text",
    "row_place",
    "row_source",
    "sort_leftovers",
    "view_leftovers",
]

#: Имя файла в рабочей папке тендера.
LEFTOVERS_NAME = "leftovers.json"

_REJECTED_NAME = "rejected.json"
_REJECTED = TypeAdapter(list[RejectedPosition])

#: Слово сравнивается по началу: окончания в томах бывают разные.
_STEM = 5

#: Доля слов позиции, которая должна быть в строке, и доля слов строки, известных позиции.
_NAME_SHARE = 0.8
_ROW_SHARE = 0.4

_WORD_RE = re.compile(r"[a-zа-яё]{3,}")
_NUMBER_RE = re.compile(r"\d[\d ]*(?:[.,]\d+)?")

#: Обозначение стандарта названием не считается: в другом томе его часто нет.
_STANDARD_WORDS = frozenset(norm_text(word) for word in ("гост", "ост", "исо", "iso", "din"))

#: Марка такой длины с цифрой узнаёт позицию сама, даже когда название разорвано.
_MARK_LENGTH = 6


@dataclass(slots=True)
class LeftItem:
    """Неразобранная строка и все места, где она встретилась."""

    row: LeftRow
    places: list[str] = field(default_factory=list)
    sources: list[SourceRef] = field(default_factory=list)


@dataclass(slots=True)
class LeftSheetView:
    """Лист, на котором таблица есть, а программа её не прочла."""

    place: str
    title: str
    reason: str
    rows: int
    source: SourceRef | None = None


@dataclass(slots=True)
class LeftView:
    """«Не разобрано», разложенное для показа.

    Attributes:
        check: Строки, похожие на поставку, которых программа нигде не прочла: их и надо проверить.
        known: Строки, прочитанные в другом месте документов: они в перечне или в «Не вошло».
        other: Работы, демонтаж, машины, показатели.
        sheets: Листы с непрочитанными таблицами, где есть строки, похожие на поставку.
        gaps: Пропуски в нумерации позиций.
    """

    check: list[LeftItem] = field(default_factory=list)
    known: list[LeftItem] = field(default_factory=list)
    other: list[LeftItem] = field(default_factory=list)
    sheets: list[LeftSheetView] = field(default_factory=list)
    gaps: list[LeftGap] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        """True, когда показывать нечего."""
        return not (self.check or self.known or self.other or self.sheets or self.gaps)


def load_leftovers(folder: str | Path) -> Leftovers | None:
    """Неразобранное из рабочей папки; ``None``, если тендер обработан до появления учёта."""
    path = Path(folder) / LEFTOVERS_NAME
    if not path.is_file():
        return None
    return Leftovers.model_validate_json(path.read_text(encoding="utf-8"))


def _place(file: str, page: int | None, sheet: str | None) -> str:
    parts = [file]
    if sheet:
        parts.append(f"лист «{sheet}»")
    if page is not None:
        parts.append(f"стр. {page}")
    return ", ".join(parts)


def row_place(row: LeftRow) -> str:
    """Место строки: файл, лист, страница и таблица."""
    place = _place(row.file, row.page, row.sheet)
    return f"{place}, таблица {row.table}" if row.table is not None else place


def row_source(row: LeftRow) -> SourceRef:
    """Ссылка на место строки, по которой открывается документ."""
    return SourceRef(
        file=row.file,
        sheet=row.sheet,
        page=row.page,
        table=row.table,
        row=row.row,
        snippet=row.text,
    )


def gap_place(gap: LeftGap) -> str:
    """Место пропуска в нумерации: файл, страница и таблица."""
    place = _place(gap.file, gap.page, None)
    return f"{place}, таблица {gap.table}" if gap.table is not None else place


def plain_text(text: str) -> str:
    """Текст для ячейки Excel: знак в начале не должен сделать из него формулу."""
    return f"'{text}" if text.startswith(("=", "+", "@")) else text


def _stems(text: str) -> set[str]:
    words = _WORD_RE.findall(norm_text(text))
    return {word[:_STEM] for word in words if word not in _STANDARD_WORDS}


def _amounts(text: str) -> set[float]:
    """Числа, стоящие в ячейках строки отдельно, в том числе через дробь."""
    found: set[float] = set()
    for cell in text.split(" | "):
        for part in cell.split("/"):
            if has_quantity(part) and (match := _NUMBER_RE.match(part.strip())):
                found.add(float(match.group().replace(" ", "").replace(",", ".")))
    return found


def _squashed(text: str) -> str:
    """Только буквы и цифры: перенос строки рвёт марку на дефисе."""
    return re.sub(r"[\W_]+", "", norm_text(text))


def _own_mark(position: Position) -> str:
    """Марка, по которой позицию можно узнать без названия; иначе пусто."""
    mark = _squashed(position.mark or "")
    return mark if len(mark) >= _MARK_LENGTH and re.search(r"\d", mark) and re.search(r"[^\W\d]", mark) else ""


class _Known:
    """Прочитанные позиции, подготовленные для поиска: одна строка сверяется со всеми."""

    def __init__(self, positions: list[Position]) -> None:
        self._items = []
        for position in positions:
            text = name_with_mark(position)
            if position.quantity is not None and _stems(text):
                marks = numeric_tokens(norm_text(text))
                self._items.append((position.quantity, _stems(text), marks, _own_mark(position)))

    def has(self, row: LeftRow) -> bool:
        """True, когда прочитано то же количество с той же маркой или тем же названием."""
        amounts, words = _amounts(row.text), _stems(row.text)
        numbers = numeric_tokens(norm_text(row.text))
        squashed = [_squashed(cell) for cell in row.text.split(" | ")]
        for quantity, stems, marks, mark in self._items:
            if quantity not in amounts:
                continue
            if mark and mark in squashed:
                return True
            enough = max(_NAME_SHARE * len(stems), _ROW_SHARE * len(words))
            if marks <= numbers and len(stems & words) >= enough:
                return True
        return False


def _key(row: LeftRow) -> str:
    """Строка без номера позиции: в другом томе номер у неё другой."""
    cells = row.text.split(" | ")
    if len(cells) > 1 and re.fullmatch(r"[\d.]+", cells[0]):
        cells = cells[1:]
    return re.sub(r"\W+", "", norm_text("".join(cells)))


def _merged(rows: list[LeftRow]) -> list[LeftItem]:
    items: dict[str, LeftItem] = {}
    for row in rows:
        item = items.setdefault(_key(row), LeftItem(row))
        place = row_place(row)
        if place not in item.places:
            item.places.append(place)
            item.sources.append(row_source(row))
    return list(items.values())


def _sheet_view(
    file: str, page: int | None, sheet: str | None, title: str, reason: str, rows: int
) -> LeftSheetView:
    source = SourceRef(file=file, page=page, sheet=sheet)
    return LeftSheetView(_place(file, page, sheet), title, reason, rows, source)


def sort_leftovers(left: Leftovers, positions: list[Position]) -> LeftView:
    """Разложить неразобранное: проверить, прочитано в другом месте, не поставка.

    Args:
        left: Неразобранное из :func:`load_leftovers`.
        positions: Все прочитанные позиции: перечень и отброшенные строки.
    """
    known = _Known(positions)
    supply = [row for row in left.rows if row.supply]
    in_list = [known.has(row) for row in supply]

    # Таблица работ или демонтажа листом для проверки не считается: её строки в «не поставке».
    counts = Counter(
        (row.file, row.page, row.sheet, row.table_title, row.reason)
        for row in supply
        if not row.table_read
    )
    sheets = [
        _sheet_view(file, page, sheet, title, reason, number)
        for (file, page, sheet, title, reason), number in counts.items()
    ]
    sheets += [_sheet_view(s.file, s.page, s.sheet, "", s.reason, 0) for s in left.sheets]

    return LeftView(
        check=_merged([row for row, found in zip(supply, in_list) if not found]),
        known=_merged([row for row, found in zip(supply, in_list) if found]),
        other=_merged([row for row in left.rows if not row.supply]),
        sheets=sheets,
        gaps=list(left.gaps),
    )


def view_leftovers(folder: str | Path) -> LeftView | None:
    """«Не разобрано» тендера с учётом перечня, отброшенных строк и правок.

    Строка, которую пользователь дописал в перечень, из списка для проверки уходит.
    Удалённая им — не возвращается: программа её прочла, решение уже принято.

    Returns:
        ``None``, если тендер обработан до появления учёта строк.
    """
    work = Path(folder)
    left = load_leftovers(work)
    if left is None:
        return None
    positions, edits, stale = open_edits(work)
    kept, _ = final_positions(positions, Edits(base=edits.base) if stale else edits)
    path = work / _REJECTED_NAME
    rejected = _REJECTED.validate_json(path.read_bytes()) if path.is_file() else []
    # Строка сметы в перечень не идёт: по ней нельзя считать, что материал уже прочитан.
    read = [item.position for item in rejected if ESTIMATE_SUPPLY not in item.position.flags]
    return sort_leftovers(left, [*positions, *kept, *read])
