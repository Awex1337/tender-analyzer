"""Разбор таблиц Word-документов пакета тендера на позиции.

Модуль работает только на ``python-docx`` и регулярных выражениях: никаких
обращений к LLM и к сети. Абзацы документа в этой фазе не разбираются —
обрабатываются только таблицы, найденные в теле документа.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from docx import Document
from docx.table import Table
from docx.text.paragraph import Paragraph
from rapidfuzz import fuzz
from pydantic import BaseModel, Field

from tender.extract.base import ExtractResult, snippet
from tender.extract.vor_formula import U, fix_unit
from tender.ingest.inventory import DocumentRecord
from tender.normalize import norm_text
from tender.schema import Category, Position, SourceRef

if TYPE_CHECKING:  # pragma: no cover - только для подсказок типов
    from tender.llm.client import LLMClient

__all__ = ["extract"]

# Ключевые слова ролей колонок: это стемы, чтобы подходили любые словоформы.
# Порядок проверки закреплён в ``_ROLE_ORDER`` и здесь не важен.
_DEMOLISH_KEYWORDS = ("демонтир",)
_NAME_KEYWORDS = ("наименован", "вид оборудован", "тип устанавлива")
_UNIT_KEYWORDS = ("ед изм", "единиц")
_QTY_KEYWORDS = ("кол-во", "кол во", "количеств")
_NOTE_KEYWORDS = ("примечан",)
_MARK_KEYWORDS = ("марк", "обозначен", "тип")
_PARAMS_KEYWORDS = ("характеристик", "основные параметр", "тип оборудован")

# Короткие ключевые слова: ищутся только как отдельные слова простой формы
# заголовка, никогда как подстрока и никогда в сжатой форме.
_SHORT_KEYWORDS = frozenset({"кол", "тип"})

# Ключевые слова, при наличии которых «тип» ролью марки не считается.
_MARK_EXCLUDES = ("тип устанавлива", "тип демонтир", "тип сигнал", "тип оборудован")

# Максимальная длина сжатой заголовка «ед…», который считается единицей измерения.
_UNIT_COMPRESSED_LIMIT = 8

# Заголовки колонки нумерации строк: роль «количество» они получить не должны.
_NUMBER_HEADERS = ("№", "N", "N/N", "N/N-п")

# Минимум непустых ячеек в строке нумерации колонок («1 2 3 4 5»).
_MIN_NUMBERING_CELLS = 3

# Ключевые слова таблицы требований.
_REQUIREMENT_KEYWORDS = ("требуемое значение", "наименование параметра")

# Заголовок таблицы требований: роль колонок не определяется.
_REQUIREMENT_ROLES: dict[str, int] = {}

# Порог схожести наименования позиции и заголовка таблицы требований.
_REQUIREMENT_MIN_SCORE = 80.0

# Максимальная длина ``section`` позиции.
_SECTION_LIMIT = 200

# Строка, состоящая только из цифр и разделителей (нумерация строк).
_ONLY_DIGITS_RE = re.compile(r"[\d\s.,]+")

# Количество в ячейке: число, за которым идёт остаток текста.
_QTY_RE = re.compile(r"\s*(\d[\d\s]*(?:[.,]\d+)?)\s*(.*)$", re.S)

# Единица измерения в начале остатка после числа.
_UNIT_RE = re.compile(r"(" + U + r"|компл\w*|элемент\w*)\.?")

# Символы, обрезаемые по краям наименования и остатка.
_TRIM_CHARS = " ,;:-–—"
_NOTE_TRIM_CHARS = " .,;"

# Пунктуация: в простой форме заголовка превращается в пробелы.
_PUNCT_RE = re.compile(r"[^\w\s]", re.UNICODE)

# Всё, кроме букв и цифр: сжатая форма заголовка и ключевого слова.
_NON_ALNUM_RE = re.compile(r"[^\w]", re.UNICODE)

# Разделители слов: пробелы и дефисы (в простой форме заголовка).
_WORD_SPLIT_RE = re.compile(r"[\s-]+")

# Заглавные буквы (кириллица и латиница) в значении колонки параметров.
_UPPER_RE = re.compile(r"[А-ЯЁA-Z]")

# Любая буква (кириллица или латиница) в значении колонки параметров.
_LETTER_RE = re.compile(r"[А-Яа-яЁёA-Za-z]")

# Максимальная длина значения, которое считается обозначением продукции.
_DESIGNATION_LIMIT = 60

# Роль колонки: ``dismantle`` — демонтируемое, ``name`` — наименование и так далее.
_Role = str

# Порядок проверки ролей: одна колонка получает ровно одну роль.
_ROLE_ORDER: tuple[str, ...] = ("dismantle", "name", "unit", "qty", "note", "mark", "params")


class _Table(BaseModel):
    """Таблица документа, подготовленная к разбору."""

    number: int
    heading: str | None = None
    rows: list[list[str]] = Field(default_factory=list)
    roles: dict[str, int] = Field(default_factory=dict)
    is_requirement: bool = False
    #: 1-based номер первой строки данных внутри ``table.rows`` документа.
    first_row_index: int = 1


def _tag_name(element: object) -> str:
    """Имя элемента XML без пространства имён."""
    tag = getattr(element, "tag", "")
    return tag.rpartition("}")[2]


def _has_digit(text: str) -> bool:
    """Есть ли в тексте хотя бы одна цифра."""
    return any(char.isdigit() for char in text)


def _header_forms(cell: str) -> tuple[str, str]:
    """Две формы заголовка колонки: простая и сжатая.

    Простая форма: ``norm_text`` (нижний регистр, ``ё`` -> ``е``), пунктуация
    заменяется пробелами и повторы пробелов сворачиваются — «Ед.изм.» даёт
    «ед изм», «Кол-во» даёт «кол во». Сжатая форма: только буквы и цифры без
    пробелов — «Ед. изм.» даёт «едизм». Ключевые слова сравниваются в обеих
    формах, поэтому написание заголовка роли не мешает.
    """
    spaced = " ".join(_PUNCT_RE.sub(" ", norm_text(cell)).split())
    return spaced, _NON_ALNUM_RE.sub("", norm_text(cell))


def _match_role(header: str, keywords: tuple[str, ...]) -> bool:
    """Есть ли в заголовке колонки одно из ключевых слов-стемов.

    Ключевое слово считается найденным, если оно является подстрокой простой
    формы заголовка либо его сжатой формы. Короткие слова (``_SHORT_KEYWORDS``)
    ищутся только как отдельные слова простой формы.
    """
    spaced, compressed = _header_forms(header)
    for keyword in keywords:
        if keyword in _SHORT_KEYWORDS:
            if keyword in _WORD_SPLIT_RE.split(spaced):
                return True
            continue
        if keyword in spaced or _NON_ALNUM_RE.sub("", keyword) in compressed:
            return True
    return False


def _is_unit_header(header: str) -> bool:
    """Колонка единиц измерения: ключевое слово или короткий заголовок на «ед»."""
    if _match_role(header, _UNIT_KEYWORDS):
        return True
    _, compressed = _header_forms(header)
    return compressed.startswith("ед") and len(compressed) <= _UNIT_COMPRESSED_LIMIT


def _is_qty_header(header: str) -> bool:
    """Колонка количества: ключевое слово или отдельное слово «кол».

    Колонка нумерации строк («№») ролью количества не считается: иначе строка
    вида «1 | Шкаф ШЭ | шт | 5» давала бы позицию с количеством 1 вместо
    пропуска нумерации.
    """
    if norm_text(header) in _NUMBER_HEADERS:
        return False
    return _match_role(header, _QTY_KEYWORDS)


def _is_mark_header(header: str) -> bool:
    """Колонка марки: «марка», «обозначение» или «тип» как отдельное слово.

    «Тип» не даёт роль марки, если речь о типе устанавливаемого, демонтируемого,
    сигнального или оборудования: такие колонки разбираются как наименование,
    демонтируемое или параметры.
    """
    if _match_role(header, _MARK_EXCLUDES):
        return False
    return _match_role(header, _MARK_KEYWORDS)


def _assign_roles(header: list[str]) -> dict[str, int]:
    """Назначить каждой роли первую подошедшую колонку: ``{роль: индекс колонки}``.

    Порядок проверки закреплён: демонтируемое, наименование, единица, количество,
    примечание, марка, параметры. Одна колонка получает ровно одну роль, а
    соседние колонки со склеенной ячейкой (одинаковая подпись) роль не получают.
    """
    roles: dict[str, int] = {}
    claimed: set[int] = set()

    for index, cell in enumerate(header):
        if index in claimed:
            continue
        # Склеенная ячейка заголовка повторяет подпись в соседних колонках.
        claimed.update(
            other for other, value in enumerate(header) if other != index and value == cell
        )

        # Колонка демонтируемого получает только эту роль и никогда не становится
        # количеством или наименованием.
        if _match_role(cell, _DEMOLISH_KEYWORDS):
            roles.setdefault("dismantle", index)
            continue

        for role in _ROLE_ORDER:
            if role in roles:
                continue
            if _role_matches(role, cell):
                roles[role] = index
                break

    return roles


def _role_matches(role: str, header: str) -> bool:
    """Подошла ли колонка роли ``role`` по её заголовку."""
    if role == "unit":
        return _is_unit_header(header)
    if role == "qty":
        return _is_qty_header(header)
    if role == "mark":
        return _is_mark_header(header)
    return _match_role(header, _ROLE_KEYWORDS[role])


def _is_requirement_header(header: list[str]) -> bool:
    """Таблица требований: в заголовке есть «требуемое значение» или «наименование параметра»."""
    return _match_role(" ".join(header), _REQUIREMENT_KEYWORDS)


# Ключевые слова ролей, проверяемых по общему правилу ``_match_role``.
_ROLE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "dismantle": _DEMOLISH_KEYWORDS,
    "name": _NAME_KEYWORDS,
    "note": _NOTE_KEYWORDS,
    "params": _PARAMS_KEYWORDS,
}


def _is_numbering_row(cells: list[str]) -> bool:
    """Строка нумерации: все непустые ячейки состоят только из цифр.

    Требуются минимум три непустые ячейки: строка с одним номером («1») неотличима
    от строки данных, а нумерация колонок всегда занимает несколько колонок.
    """
    values = [cell for cell in cells if cell]
    if len(values) < _MIN_NUMBERING_CELLS:
        return False
    return all(_ONLY_DIGITS_RE.fullmatch(cell) for cell in values)


def _glue_header(row0: list[str], row1: list[str]) -> list[str] | None:
    """Склеенный заголовок или ``None``, если вторая строка заголовком не является.

    Строка не склеивается, если содержит цифры (нумерация колонок) либо в ней
    меньше двух различных непустых значений (одиночный подзаголовок или пустая строка).
    """
    values = [cell for cell in row1 if cell]
    if _has_digit(" ".join(row1)) or len(set(values)) < 2:
        return None

    merged: list[str] = []
    for index, cell in enumerate(row0):
        extra = row1[index] if index < len(row1) else ""
        merged.append(f"{cell} {extra}".strip() if extra and extra != cell else cell)
    return merged


def _read_table(number: int, table: Table, heading: str | None) -> _Table:
    """Прочитать таблицу: заголовок (со склейкой строк) и роли колонок."""
    rows = [[cell.text.strip() for cell in row.cells] for row in table.rows]
    if not rows:
        return _Table(number=number, heading=heading)

    header = rows[0]
    data_start = 1
    if len(rows) > 1:
        merged = _glue_header(header, rows[1])
        if merged is not None:
            header = merged
            data_start = 2
        elif _is_numbering_row(rows[1]):
            # Строка нумерации колонок («1 2 3 4 5») — не заголовок и не данные.
            data_start = 2

    is_requirement = _is_requirement_header(header)
    roles = _REQUIREMENT_ROLES if is_requirement else _assign_roles(header)
    return _Table(
        number=number,
        heading=heading,
        rows=rows[data_start:],
        roles=roles,
        is_requirement=is_requirement,
        first_row_index=data_start + 1,
    )


def _is_group_row(cells: list[str], name_index: int | None) -> bool:
    """Строка-группа: все непустые ячейки одинаковы либо заполнена только колонка наименования."""
    values = [cell for cell in cells if cell]
    if not values:
        return False
    if len(set(values)) == 1:
        return True
    if name_index is None:
        return False
    return len(values) == 1 and name_index < len(cells) and cells[name_index] == values[0]


def _group_category(text: str) -> Category | None:
    """Категория по тексту строки-группы."""
    normalized = norm_text(text)
    if normalized.startswith("оборудован"):
        return Category.EQUIPMENT
    if normalized.startswith("материал"):
        return Category.MATERIAL
    return None


def _parse_quantity(cell: str) -> tuple[float | None, str | None, str | None]:
    """Разобрать ячейку количества: ``(quantity, unit, note)``."""
    text = cell.strip()
    if not text:
        return None, None, None

    match = _QTY_RE.match(text)
    if match is None:
        return None, None, text.strip(_NOTE_TRIM_CHARS) or None

    quantity = float(re.sub(r"\s+", "", match.group(1)).replace(",", "."))
    rest = match.group(2).strip()
    if not rest:
        return quantity, None, None

    unit_match = _UNIT_RE.match(rest)
    if unit_match is None:
        return quantity, None, rest.strip(_NOTE_TRIM_CHARS) or None

    token = unit_match.group(1)
    unit = "шт" if token.startswith("элемент") else fix_unit(token)
    tail = rest[unit_match.end() :].strip(_NOTE_TRIM_CHARS)
    return quantity, unit, tail or None


def _flatten(text: str) -> str:
    """Текст в одну строку: переводы строк становятся пробелами, пробелы сворачиваются."""
    return " ".join(text.split())


def _looks_like_designation(text: str) -> bool:
    """Похоже ли значение колонки параметров на обозначение продукции.

    Обозначение — короткая запись без запятой, с хотя бы одной цифрой и хотя бы
    одной заглавной буквой: «ШО-220/II УХЛ1». Запись вида «0,4 кВ, до 630 А»
    обозначением не считается: в ней есть запятая.
    """
    flat = _flatten(text)
    if not flat or len(flat) > _DESIGNATION_LIMIT or "," in flat:
        return False
    return any(char.isdigit() for char in flat) and bool(_LETTER_RE.search(flat))


def _unique_cells(cells: list[str]) -> list[str]:
    """Непустые ячейки без повторов, в исходном порядке."""
    seen: list[str] = []
    for cell in cells:
        if cell and cell not in seen:
            seen.append(cell)
    return seen


def _position_from_row(
    doc: DocumentRecord,
    table: _Table,
    row_index: int,
    cells: list[str],
    group: str | None,
    category: Category | None,
) -> Position | None:
    """Собрать позицию из строки данных; ``None`` — строка позицией не является."""
    name_index = table.roles.get("name")
    name = cells[name_index].strip() if name_index is not None and name_index < len(cells) else ""
    if not name or _ONLY_DIGITS_RE.fullmatch(name):
        return None

    quantity: float | None = None
    unit: str | None = None
    mark: str | None = None
    notes: list[str] = []
    characteristics: str | None = None

    qty_index = table.roles.get("qty")
    if qty_index is not None and qty_index < len(cells):
        quantity, unit, note = _parse_quantity(cells[qty_index])
        if note:
            notes.append(note)

    unit_index = table.roles.get("unit")
    if unit_index is not None and unit_index < len(cells):
        fixed = fix_unit(cells[unit_index])
        if fixed:
            unit = fixed

    note_index = table.roles.get("note")
    if note_index is not None and note_index < len(cells) and cells[note_index]:
        notes.append(cells[note_index].strip())

    dismantle_index = table.roles.get("dismantle")
    if dismantle_index is not None and dismantle_index < len(cells) and cells[dismantle_index]:
        notes.append(f"демонтируемое: {cells[dismantle_index].strip()}")

    mark_index = table.roles.get("mark")
    if mark_index is not None and mark_index < len(cells) and cells[mark_index]:
        mark = _flatten(cells[mark_index]) or None

    params_index = table.roles.get("params")
    if params_index is not None and params_index < len(cells) and cells[params_index]:
        value = cells[params_index].strip()
        # Без колонки марки короткое обозначение уходит в марку и не дублируется
        # в характеристиках.
        if mark is None and _looks_like_designation(value):
            mark = _flatten(value)
        else:
            characteristics = value

    return Position(
        name=name,
        mark=mark,
        unit=unit,
        quantity=quantity,
        category=category,
        group=group,
        section=(table.heading or "")[:_SECTION_LIMIT] or None,
        note="; ".join(notes) or None,
        characteristics=characteristics,
        sources=[
            SourceRef(
                file=doc.path,
                table=table.number,
                row=row_index,
                snippet=snippet(" | ".join(_unique_cells(cells))),
            )
        ],
        confidence=0.85,
    )


def _read_tables(doc: Document, heading: str | None) -> list[_Table]:
    """Прочитать таблицы тела документа в порядке следования."""
    tables: list[_Table] = []
    number = 0
    for child in doc.element.body.iterchildren():
        tag = _tag_name(child)
        if tag == "p":
            text = Paragraph(child, doc).text.strip()
            if text:
                heading = text
        elif tag == "tbl":
            # Вложенные таблицы (``tbl`` внутри ячейки) игнорируются.
            if any(_tag_name(parent) == "tc" for parent in child.iterancestors()):
                continue
            number += 1
            tables.append(_read_table(number, Table(child, doc), heading))
    return tables


def _requirement_text(table: _Table) -> str:
    """Строки «параметр: значение» из таблицы требований."""
    lines: list[str] = []
    for cells in table.rows:
        parts = [cell.strip() for cell in cells if cell.strip()]
        if len(parts) < 2:
            continue
        lines.append(f"{parts[0]}: {parts[1]}")
    return "\n".join(lines)


def _best_position(
    positions: list[Position], heading: str | None
) -> Position | None:
    """Позиция с наибольшим ``partial_ratio`` относительно заголовка таблицы требований.

    Простая проверка на подстроку недостаточна: формы слов в русском языке
    различаются, например «Шкаф ШЭ» и «Требования к шкафу ШЭ».
    """
    if not heading or not positions:
        return None

    target = norm_text(heading)
    best: Position | None = None
    best_score = 0.0
    for position in positions:
        score = fuzz.partial_ratio(norm_text(position.name), target)
        if score > best_score:
            best, best_score = position, score
    return best if best_score >= _REQUIREMENT_MIN_SCORE else None


def _apply_requirements(
    tables: list[_Table], built: dict[int, list[Position]]
) -> None:
    """Дописать текст таблиц требований в характеристики подходящих позиций."""
    for index, table in enumerate(tables):
        if not table.is_requirement:
            continue

        text = _requirement_text(table)
        if not text:
            continue

        # Кандидаты — из ближайшей позиционной таблицы выше, заголовок — из таблицы требований.
        target: Position | None = None
        for previous in reversed(tables[:index]):
            if previous.is_requirement:
                continue
            target = _best_position(built.get(previous.number, []), table.heading)
            if target is not None:
                break

        if target is None:
            continue
        target.characteristics = (
            f"{target.characteristics}\n{text}" if target.characteristics else text
        )


def extract(
    doc: DocumentRecord, path: Path, llm: LLMClient | None = None
) -> ExtractResult:
    """Разобрать таблицы Word-документа на позиции.

    Абзацы документа в этой фазе не обрабатываются: извлекаются только таблицы.
    Позиционная таблица (есть колонки наименования и количества) даёт позиции,
    таблица требований дописывает характеристики уже найденным позициям, остальные
    таблицы (сигналы, характеристики, графики) пропускаются.

    Args:
        doc: Запись описи документа.
        path: Путь к файлу ``.docx``.
        llm: Клиент LLM; в этой фазе не используется.

    Returns:
        :class:`ExtractResult` с позициями и предупреждениями.
    """
    document = Document(path)
    tables = _read_tables(document, None)

    positions: list[Position] = []
    built: dict[int, list[Position]] = {}
    group: str | None = None
    category: Category | None = None

    for table in tables:
        if table.is_requirement or "name" not in table.roles or "qty" not in table.roles:
            continue

        table_positions: list[Position] = []
        for offset, cells in enumerate(table.rows):
            row_index = table.first_row_index + offset
            if _is_numbering_row(cells):
                continue
            if _is_group_row(cells, table.roles.get("name")):
                text = next(cell for cell in cells if cell)
                group = text
                category = _group_category(text)
                continue
            position = _position_from_row(doc, table, row_index, cells, group, category)
            if position is not None:
                table_positions.append(position)

        built[table.number] = table_positions
        positions.extend(table_positions)

    _apply_requirements(tables, built)
    return ExtractResult(positions=positions)
