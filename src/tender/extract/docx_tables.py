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

# Ключевые слова ролей колонок: порядок важен, первое совпадение выигрывает.
_DEMOLISH_KEYWORDS = ("демонтир",)
_NAME_KEYWORDS = ("наименование", "вид оборудования", "тип устанавливаемого")
_UNIT_KEYWORDS = ("ед изм", "единица")
_QTY_KEYWORDS = ("кол-во", "кол во", "количество")
_NOTE_KEYWORDS = ("примечан",)
_PARAMS_KEYWORDS = (
    "основные параметры",
    "тип оборудования",
    "технические характеристики",
)

# Заголовки колонки нумерации строк: роль «количество» они получить не должны.
_NUMBER_HEADERS = ("№", "N", "N/N", "N/N-п")

# Минимум непустых ячеек в строке нумерации колонок («1 2 3 4 5»).
_MIN_NUMBERING_CELLS = 3

# Ключевые слова таблицы требований.
_REQUIREMENT_KEYWORDS = ("требуемое значение", "наименование параметра")

# Заголовок таблицы требований: роль колонок не определяется.
_REQUIREMENT_ROLES: dict[int, _Role] = {}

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

# Роль колонки: ``dismantle`` — демонтируемое, ``name`` — наименование и так далее.
_Role = str


class _Table(BaseModel):
    """Таблица документа, подготовленная к разбору."""

    number: int
    heading: str | None = None
    rows: list[list[str]] = Field(default_factory=list)
    roles: dict[int, _Role] = Field(default_factory=dict)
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


def _header_variants(cell: str) -> tuple[str, ...]:
    """Варианты заголовка колонки: нормализованный текст без точек и с дефисом-пробелом.

    Дефис заменяется пробелом обязательно: ``norm_text`` убирает точки и приводит
    текст к нижнему регистру, поэтому «Кол-во» превращается в «колво», а «Ед. изм.»
    — в «ед изм». Без этой замены ключевые слова с дефисом никогда не совпадают.
    """
    base = norm_text(cell).replace(".", "")
    return (base, base.replace("-", " "))


def _match_role(header: str, keywords: tuple[str, ...]) -> bool:
    """Есть ли в заголовке колонки одно из ключевых слов."""
    variants = _header_variants(header)
    return any(keyword in variant for variant in variants for keyword in keywords)


def _is_unit_header(header: str) -> bool:
    """Колонка единиц измерения: ключевое слово или заголовок, начинающийся с «ед »."""
    if _match_role(header, _UNIT_KEYWORDS):
        return True
    return any(variant.startswith("ед ") for variant in _header_variants(header))


def _is_qty_header(header: str) -> bool:
    """Колонка количества: ключевое слово или слово, начинающееся на «кол».

    ``norm_text`` убирает дефисы вместе с точками, поэтому «Кол-во» превращается
    в «колво»: отдельное слово «кол» здесь не встречается, а «колво» — это слово,
    которое начинается на «кол». Колонка нумерации строк («№») ролью количества
    не считается: иначе строка вида «1 | Шкаф ШЭ | шт | 5» давала бы позицию
    с количеством 1 вместо пропуска нумерации.
    """
    if _match_role(header, _QTY_KEYWORDS):
        return True
    if norm_text(header) in _NUMBER_HEADERS:
        return False
    for variant in _header_variants(header):
        for word in variant.replace("_", " ").split():
            if word == "кол" or word.startswith("кол"):
                return True
    return False


def _assign_roles(header: list[str]) -> dict[int, _Role]:
    """Назначить каждой колонке первую подошедшую роль; роль берётся один раз."""
    roles: dict[int, _Role] = {}
    taken: set[_Role] = set()

    for index, cell in enumerate(header):
        # Колонка демонтируемого получает только эту роль и никогда не становится
        # количеством или наименованием.
        if _match_role(cell, _DEMOLISH_KEYWORDS):
            roles[index] = "dismantle"
            taken.add("dismantle")
            continue

        # Количество проверяется раньше характеристик: заголовок «Количество
        # монтируемого оборудования» содержит и «тип оборудования»... то есть
        # «...во оборудования», поэтому порядок ролей здесь принципиален.
        for role, keywords in (
            ("name", _NAME_KEYWORDS),
            ("unit", ()),
            ("qty", ()),
            ("note", _NOTE_KEYWORDS),
            ("params", _PARAMS_KEYWORDS),
        ):
            if role in taken:
                continue
            matched = _match_role(cell, keywords) if keywords else (
                _is_unit_header(cell) if role == "unit" else _is_qty_header(cell)
            )
            if matched:
                roles[index] = role
                taken.add(role)
                break

    return roles


def _is_requirement_header(header: list[str]) -> bool:
    """Таблица требований: в заголовке есть «требуемое значение» или «наименование параметра»."""
    return _match_role(" ".join(header), _REQUIREMENT_KEYWORDS)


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
    notes: list[str] = []
    characteristics: str | None = None

    qty_index = table.roles.get("qty")
    # Колонка нумерации строк («№») количеством быть не может.
    if (
        qty_index is not None
        and qty_index < len(cells)
        and norm_text(table.roles.get("qty_header", "")) not in _NUMBER_HEADERS
    ):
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

    params_index = table.roles.get("params")
    if params_index is not None and params_index < len(cells) and cells[params_index]:
        characteristics = cells[params_index].strip()

    return Position(
        name=name,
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
