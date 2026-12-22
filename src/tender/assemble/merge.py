"""Связь позиций по шифру и сложение одинаковых строк внутри одной области.

Область — это лист книги VOR, весь PDF-документ или одна таблица DOCX. Внутри
области строки с одинаковым :func:`~tender.assemble.compare.sum_key` и единицей
измерения складываются в одну позицию. Позиции, связанные по шифру чертежа или
опросного листа, всегда образуют отдельный предмет.

Функции не изменяют переданные объекты :class:`~tender.schema.Position`.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field

from tender.normalize import norm_text
from tender.schema import Position

from .compare import compare_text, numbers, quantities_agree, sum_key

__all__ = ["Item", "source_rank", "link_by_code", "sum_within"]

# Ранги источников: DOCX-таблица, PDF-таблица, книга VOR, опросный лист, DOCX-текст.
_RANK_DOCX_TABLE = 1
_RANK_PDF_TABLE = 2
_RANK_VOR = 3
_RANK_QUESTIONNAIRE = 4
_RANK_DOCX_TEXT = 5

# Штраф за распознавание: строка OCR никогда не складывается с текстовой.
_OCR_PENALTY = 10

# Уникальная область для позиций без источников: они никогда не связываются.
_UNKNOWN_AREA = "__unknown__"

# Минимальная длина слова для сравнения имён и длина общего префикса.
_MIN_WORD_LEN = 4
_PREFIX_LEN = 3

# «согласно АБ-12-ОЛ1» -> код шифра в примечании строки VOR.
_NOTE_CODE_RE = re.compile(r"согласно\s+([^\s,;]+)")

# Шаблон примечания о том же предмете на другом листе книги VOR.
_OTHER_SHEETS_NOTE = "также на листе «{sheet}»: {qty:g} {unit}"

# Точность суммирования количеств.
_QTY_PRECISION = 6


@dataclass
class Item:
    """Один предмет перечня: сводные позиции и исходные строки, их сложившие."""

    members: list[Position]
    rows: list[list[Position]]
    other_sheets: bool = False


def _digits(text: str) -> str:
    """Только цифры строки: «Б-1,6» -> «16»."""
    return re.sub(r"\D", "", text)


def _prefixes(name: str) -> set[str]:
    """Трёхбуквенные начала слов имени длиной не менее четырёх букв."""
    return {
        word[:_PREFIX_LEN]
        for word in re.findall(r"[a-zа-яё]+", norm_text(name))
        if len(word) >= _MIN_WORD_LEN
    }


def _note_code(text: str | None) -> str | None:
    """Код шифра из примечания вида «согласно АБ-12-ОЛ1»."""
    if not text:
        return None
    match = _NOTE_CODE_RE.search(norm_text(text))
    return match.group(1) if match else None


def _is_vor(p: Position) -> bool:
    """True, когда источник позиции — книга VOR (указан лист)."""
    return any(src.sheet is not None for src in p.sources)


def _is_questionnaire(p: Position) -> bool:
    """True, когда источник — опросный лист: страница без таблицы."""
    return any(src.page is not None and src.table is None for src in p.sources)


def source_rank(p: Position) -> int:
    """Ранг источника позиции: чем меньше, тем «ближе» к смете.

    DOCX-таблица — 1, PDF-таблица — 2, книга VOR — 3, опросный лист — 4,
    DOCX-текст — 5. Распознанный скан добавляет 10. Позиция без источников
    считается DOCX-текстом и никогда не связывается с другими.
    """
    if not p.sources:
        return _RANK_DOCX_TEXT

    src = p.sources[0]
    name = (src.file or "").lower()
    is_docx = name.endswith(".docx")

    if is_docx and src.table is not None:
        rank = _RANK_DOCX_TABLE
    elif src.page is not None and src.table is not None:
        rank = _RANK_PDF_TABLE
    elif src.sheet is not None:
        rank = _RANK_VOR
    elif src.page is not None:
        rank = _RANK_QUESTIONNAIRE
    else:
        rank = _RANK_DOCX_TEXT

    return rank + _OCR_PENALTY if src.ocr else rank


def _area(p: Position) -> str:
    """Ключ области: лист VOR, весь PDF-документ или одна таблица DOCX."""
    if not p.sources:
        return f"{_UNKNOWN_AREA}{id(p)}"

    src = p.sources[0]
    if src.sheet is not None:
        return f"vor:{src.sheet}"
    if src.table is not None:
        return f"table:{src.file}:{src.table}"
    return f"doc:{src.file}"


def _code_link(p: Position, row: Position) -> bool:
    """True, когда не-VOR позиция ``p`` относится к строке ``row`` по шифру."""
    code = norm_text(p.sheet_code or "")
    if not code:
        return False

    # Опросный лист: код ищется только в примечании строки VOR.
    if _is_questionnaire(p):
        return code in norm_text(row.note or "")

    haystack = norm_text(" ".join(filter(None, (row.section, row.note))))
    if code not in haystack:
        return False

    if not _prefixes(p.name) & _prefixes(row.name):
        return False

    digits = _digits(p.name)
    row_digits = _digits(row.name)
    if digits and not all(char in row_digits for char in digits):
        return False

    if not quantities_agree(p, row):
        return False

    return True


def link_by_code(positions: Sequence[Position]) -> dict[int, int]:
    """Связь «позиция чертежа или опросного листа» -> «строка книги VOR».

    Возвращает отображение индекса в ``positions`` на индекс строки VOR. Одна
    строка VOR получает не более одной связи; позиции без ``sheet_code`` и
    позиции без источников пропускаются.
    """
    vor_rows = [
        (index, position)
        for index, position in enumerate(positions)
        if _is_vor(position)
    ]
    if not vor_rows:
        return {}

    links: dict[int, int] = {}
    taken: set[int] = set()

    for index, position in enumerate(positions):
        if _is_vor(position) or not position.sources or not position.sheet_code:
            continue
        for row_index, row in vor_rows:
            if row_index in taken:
                continue
            if _code_link(position, row):
                links[index] = row_index
                taken.add(row_index)
                break

    return links


def _group_key(p: Position) -> tuple[str, str, str | None]:
    """Ключ складывания: область, сравнимый текст и единица измерения."""
    return (_area(p), sum_key(p), p.unit)


def _sum_quantity(rows: Sequence[Position]) -> float | None:
    """Сумма количеств строк, округлённая до шести знаков (``None`` при отсутствии)."""
    values = [row.quantity for row in rows if row.quantity is not None]
    if not values:
        return None
    return round(sum(values), _QTY_PRECISION)


def _member(row: Position, rows: Sequence[Position]) -> Position:
    """Копия строки с суммарным количеством; исходная позиция не меняется."""
    return row.model_copy(update={"quantity": _sum_quantity(rows)})


def _other_sheet_note(p: Position, sheet: str, qty: float | None, unit: str | None) -> str:
    """Примечание о том же предмете на другом листе книги VOR."""
    return _OTHER_SHEETS_NOTE.format(sheet=sheet, qty=qty or 0.0, unit=unit or "")


def _vor_sheet(p: Position) -> str | None:
    """Лист книги VOR, из которого получена позиция."""
    for src in p.sources:
        if src.sheet is not None:
            return src.sheet
    return None


def sum_within(positions: Sequence[Position], links: dict[int, int]) -> list[Item]:
    """Сложить одинаковые строки внутри областей и отделить связанные позиции.

    Args:
        positions: Все позиции перечня в исходном порядке.
        links: Результат :func:`link_by_code`.

    Returns:
        Предметы в порядке появления их строк. Строка VOR, связанная с позицией
        чертежа или опросного листа, всегда образует отдельный предмет вместе с
        этой позицией; сами связанные позиции отдельных предметов не образуют.
    """
    linked_rows = set(links.values())
    groups: dict[tuple[str, str, str | None], list[int]] = defaultdict(list)

    for index, position in enumerate(positions):
        if index in links:
            continue
        groups[_group_key(position)].append(index)

    # Собрать предметы для несвязанных строк.
    items: list[Item] = []
    # Для VOR-дубликатов: (sum_key, unit) -> [(sheet, item), ...]
    vor_dup_groups: dict[tuple[str, str | None], list[tuple[str, Item]]] = defaultdict(list)

    for key, indices in groups.items():
        area, sk, unit = key
        rows = [positions[index] for index in indices]
        item = Item(members=[_member(rows[0], rows)], rows=[rows])

        if area.startswith("vor:"):
            sheet = area.removeprefix("vor:")
            if indices[0] in linked_rows:
                # Связанная строка VOR — отдельный предмет с позицией чертежа.
                link_index = next(
                    index for index, row in links.items() if row == indices[0]
                )
                linked = positions[link_index]
                item.members.append(linked.model_copy())
                item.rows.append([linked])
            else:
                vor_dup_groups[(sk, unit)].append((sheet, item))
        else:
            item.other_sheets = False

        items.append(item)

    # Проставить other_sheets и заметки о дублях на других листах.
    for (sk, unit), entries in vor_dup_groups.items():
        if len(entries) <= 1:
            continue
        for _, item in entries:
            item.other_sheets = True
        for sheet_i, item_i in entries:
            notes: list[str] = []
            for sheet_j, item_j in entries:
                if sheet_i == sheet_j:
                    continue
                qty = item_j.members[0].quantity
                notes.append(_other_sheet_note(item_i.members[0], sheet_j, qty, unit))
            combined = " ".join(notes)
            existing = item_i.members[0].note
            item_i.members[0] = item_i.members[0].model_copy(
                update={"note": f"{existing} {combined}".strip() if existing else combined}
            )

    return items
