"""Разбор неразобранных ячеек ВОР через LLM.

Модуль собирает ячеек :class:`tender.extract.base.HardCell` в пакеты, отправляет
их в :class:`tender.llm.client.LLMClient` и превращает ответы в
:class:`tender.schema.Position`. Ячейки, которые модель не разобрала, уходят в
``unparsed`` и могут быть записаны в markdown-отчёт.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field
from rapidfuzz import fuzz

from tender.llm.client import LLMClient, LLMResponseError, LLMUnavailable, PromptTooLarge
from tender.llm.prompts import load_prompt
from tender.normalize import norm_text
from tender.schema import Category, Position, SourceRef

from .base import HardCell
from .vor_formula import fix_unit

__all__ = [
    "CELLS_SCHEMA",
    "CellAnswer",
    "CellPos",
    "CellsAnswer",
    "CellsResult",
    "extract_hard_cells",
    "format_cell",
    "make_batches",
    "write_unparsed",
]

# Максимальный размер пакета: ячеек и символов пользовательского текста.
_MAX_CELLS = 30
_MAX_CHARS = 12000

# Минимальное сходство наименования позиции с текстом ячейки (в процентах).
_MIN_SIMILARITY = 70

# Значение confidence для позиций, найденных моделью.
_CONFIDENCE = 0.6

# Разделитель ячеек в пользовательском тексте.
_SEPARATOR = "---"

# Наименования полей ячейки в пользовательском тексте.
_CELL_ID_LABEL = "cell_id"
_SHEET_LABEL = "Лист"
_SECTION_LABEL = "Раздел"
_WORK_LABEL = "Работа"
_TEXT_LABEL = "Текст"

# Заголовок markdown-отчёта о неразобранных ячейках.
_UNPARSED_TITLE = "# Неразобранные ячейки"

# Соответствие значения category из ответа модели.
_CATEGORIES = {"equipment": Category.EQUIPMENT, "material": Category.MATERIAL}

# Единицы после количества в свободном тексте. Технические обозначения
# внутри наименования не рассматриваются как количества.
_QTY_UNITS = (
    r"(?:п\.?\s*м|м\.?\s*п|м\s*[²³23]|"
    r"штук(?:а|и)?|шт\.?|комплект(?:а|ов)?|компл\.?|"
    r"км|кг|тн|т|м|л|ед\.?)"
)
_AFTER_NAME_QTY = re.compile(
    r"^(?:[\s,=:–—]|-(?=\s))*"
    r"(?:(?:количество|кол[.-]?во)\s*[:=–—-]?\s*)?"
    r"(?P<quantity>\d+(?:[ \u00a0]\d{3})*(?:[.,]\d+)?)"
    r"\s*(?P<unit>" + _QTY_UNITS + r")(?![\w²³])",
    re.IGNORECASE,
)
_PER_ITEM = re.compile(
    r"\b(?:на\s+(?:один|одну|1|единицу|комплект|штуку|шт\b)|"
    r"по\s+\d|удельн\w*|на\s+компл\w*)", re.IGNORECASE
)


def _literal_name(name: str) -> str:
    """Экранировать название, разрешив переносы и разные пробелы."""
    return r"\s+".join(re.escape(word) for word in name.split())


def _confirmed_quantity(pos: CellPos, cell: HardCell, peers: list[CellPos]) -> bool:
    """Проверить количество непосредственно после однозначного названия."""
    if pos.quantity is None or not pos.name.strip() or _PER_ITEM.search(cell.text):
        return False
    pattern = r"(?<![\w/–—-])" + _literal_name(pos.name) + r"(?![\w/–—-])"
    matches = list(re.finditer(pattern, cell.text, re.IGNORECASE))
    if len(matches) != 1:
        return False
    tail = cell.text[matches[0].end():]
    # Марка может быть вынесена моделью в отдельное поле.
    if (pos.mark and pos.mark.strip()
            and not re.fullmatch(r"\s*\d+(?:[.,]\d+)?\s*(?:" + _QTY_UNITS + r")?\s*", pos.mark, re.I)):
        mark = re.match(r"^[\s,]+" + _literal_name(pos.mark) + r"(?![\w/–—-])", tail, re.I)
        if mark:
            tail = tail[mark.end():]
    quantity = _AFTER_NAME_QTY.match(tail)
    if quantity is None:
        return False
    value = float(re.sub(r"\s+", "", quantity["quantity"]).replace(",", "."))
    if value != pos.quantity:
        return False
    raw_unit = quantity["unit"].lower()
    if raw_unit in {"комплект", "комплекта", "комплектов"}:
        unit = "компл"
    elif raw_unit in {"штук", "штука", "штуки"}:
        unit = "шт"
    else:
        unit = fix_unit(raw_unit)
    if pos.unit and fix_unit(pos.unit) != unit:
        return False
    rest = tail[quantity.end():]
    if not rest.strip(" \t\r\n.,;"):
        return True
    # Следующий фрагмент должен начинаться названием другой позиции.
    separator = re.match(r"^(?:[ \t\u00a0]*[,;][ \t\r\n\u00a0]*|[ \t\u00a0]*\r?\n\s*)", rest)
    if separator is None:
        return False
    following = rest[separator.end():]
    return any(
        peer is not pos and peer.name.strip() and
        re.match(_literal_name(peer.name) + r"(?![\w/–—-])", following, re.I)
        for peer in peers
    )


class CellPos(BaseModel):
    """Одна позиция, найденная моделью в ячейке «Формула»."""

    name: str
    mark: str | None = None
    quantity: float | None = None
    unit: str | None = None
    category: str | None = None


class CellAnswer(BaseModel):
    """Ответ модели по одной ячейке."""

    cell_id: str
    positions: list[CellPos] = Field(default_factory=list)


class CellsAnswer(BaseModel):
    """Ответ модели по пакету ячеек."""

    items: list[CellAnswer] = Field(default_factory=list)


class CellsResult(BaseModel):
    """Итог разбора ячеек: позиции, неразобранные ячейки и предупреждения."""

    positions: list[Position] = Field(default_factory=list)
    unparsed: list[HardCell] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    calls: int = 0


def _nullable(type_: dict[str, Any]) -> dict[str, Any]:
    """Схема поля, которое может прийти как ``null``."""
    return {"type": [type_, "null"]}


def _object(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    """Строгая JSON-схема объекта: все поля обязательны, лишние запрещены."""
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


# Схема ответа: строгий режим требует перечислить все ключи объекта.
CELLS_SCHEMA: dict[str, Any] = _object(
    {
        "items": {
            "type": "array",
            "items": _object(
                {
                    "cell_id": {"type": "string"},
                    "positions": {
                        "type": "array",
                        "items": _object(
                            {
                                "name": {"type": "string"},
                                "mark": _nullable("string"),
                                "quantity": _nullable("number"),
                                "unit": _nullable("string"),
                                "category": {
                                    "type": ["string", "null"],
                                    "enum": ["equipment", "material", None],
                                },
                            },
                            ["name", "mark", "quantity", "unit", "category"],
                        ),
                    },
                },
                ["cell_id", "positions"],
            ),
        }
    },
    ["items"],
)


def format_cell(cell: HardCell) -> str:
    """Текст одной ячейки для пользовательского сообщения."""
    return (
        f"{_CELL_ID_LABEL}: {cell.cell_id}\n"
        f"{_SHEET_LABEL}: {cell.sheet or ''}\n"
        f"{_SECTION_LABEL}: {cell.section or ''}\n"
        f"{_WORK_LABEL}: {cell.work_name or ''}\n"
        f"{_TEXT_LABEL}: {cell.text}\n"
        f"{_SEPARATOR}\n"
    )


def make_batches(
    cells: list[HardCell], max_cells: int = _MAX_CELLS, max_chars: int = _MAX_CHARS
) -> list[list[HardCell]]:
    """Разбить ячейки на пакеты по числу ячеек и длине пользовательского текста.

    Пакет закрывается, когда добавление следующей ячейки превысит ``max_cells``
    или ``max_chars`` символов. Одна ячейка длиннее ``max_chars`` образует
    отдельный пакет.

    Args:
        cells: Ячейки в исходном порядке.
        max_cells: Максимум ячеек в пакете.
        max_chars: Максимум символов пользовательского текста в пакете.

    Returns:
        Список пакетов ячеек; пустой список ячеек даёт пустой список пакетов.
    """
    batches: list[list[HardCell]] = []
    batch: list[HardCell] = []
    size = 0

    for cell in cells:
        cell_chars = len(format_cell(cell))
        if batch and (len(batch) >= max_cells or size + cell_chars > max_chars):
            batches.append(batch)
            batch = []
            size = 0
        batch.append(cell)
        size += cell_chars

    if batch:
        batches.append(batch)
    return batches


def _to_position(pos: CellPos, cell: HardCell, confirmed: bool) -> Position:
    """Собрать :class:`tender.schema.Position` из ответа модели."""
    return Position(
        name=pos.name,
        mark=pos.mark,
        quantity=pos.quantity if confirmed else None,
        unit=fix_unit(pos.unit),
        category=_CATEGORIES.get((pos.category or "").lower()),
        group=cell.sheet,
        section=cell.section,
        site=cell.site,
        sources=[
            SourceRef(
                file=cell.file,
                sheet=cell.sheet,
                table=cell.table,
                row=cell.row,
                snippet=cell.text[:300],
            )
        ],
        confidence=_CONFIDENCE,
        flags=["qty_unverified"] if pos.quantity is not None and not confirmed else [],
    )


def _check_name(pos: CellPos, cell: HardCell) -> bool:
    """Проверить, что наименование позиции действительно встречается в ячейке."""
    score = fuzz.token_set_ratio(norm_text(pos.name), norm_text(cell.text))
    if score >= _MIN_SIMILARITY:
        return True
    return False


def _apply_answer(
    answer: CellAnswer,
    batch: list[HardCell],
    result: CellsResult,
) -> None:
    """Перенести позиции одного ответа в результат разбора."""
    by_id = {cell.cell_id: cell for cell in batch}
    cell = by_id.get(answer.cell_id)
    if cell is None:
        result.warnings.append(
            f"LLM вернул неизвестную ячейку {answer.cell_id}, ответ отброшен"
        )
        return

    for pos in answer.positions:
        if not _check_name(pos, cell):
            result.warnings.append(
                f"ячейка {answer.cell_id}: позиция «{pos.name}» не найдена "
                "в тексте ячейки, отброшена"
            )
            continue
        confirmed = _confirmed_quantity(pos, cell, answer.positions)
        if pos.quantity is not None and not confirmed:
            result.warnings.append(
                f"ячейка {answer.cell_id}: количество позиции «{pos.name}» "
                "не подтверждено текстом ячейки, требуется проверка"
            )
        result.positions.append(_to_position(pos, cell, confirmed))


def extract_hard_cells(cells: list[HardCell], llm: LLMClient | None) -> CellsResult:
    """Разобрать ячейки ВОР через LLM, собрав позиции и список неразобранного.

    Args:
        cells: Ячейки, текст которых не удалось разобрать регулярными правилами.
        llm: Клиент LLM или ``None``, если LLM в прогоне не используется.

    Returns:
        :class:`CellsResult` с позициями, неразобранными ячейками,
        предупреждениями и числом запросов к модели.
    """
    result = CellsResult()
    if not cells:
        return result
    if llm is None:
        result.unparsed = list(cells)
        return result

    system = load_prompt("common") + "\n\n" + load_prompt("cells")

    for batch in make_batches(cells):
        user = "".join(format_cell(cell) for cell in batch)
        try:
            answer = llm.extract_json(system, user, CELLS_SCHEMA, CellsAnswer)
        except LLMUnavailable as error:
            result.warnings.append(f"LLM недоступен: {error}")
            result.unparsed.extend(batch)
            result.unparsed.extend(
                cell
                for later in make_batches(cells)[make_batches(cells).index(batch) + 1 :]
                for cell in later
            )
            break
        except (PromptTooLarge, LLMResponseError) as error:
            result.warnings.append(f"LLM не разобрал ячейки: {error}")
            result.unparsed.extend(batch)
            continue
        finally:
            result.calls += 1

        seen: set[str] = set()
        for item in answer.items:
            seen.add(item.cell_id)
            _apply_answer(item, batch, result)

        result.unparsed.extend(
            cell for cell in batch if cell.cell_id not in seen
        )

    return result


def write_unparsed(cells: list[HardCell], path: str | Path) -> None:
    """Записать неразобранные ячейки в markdown-отчёт ``path``.

    Родительские каталоги создаются по необходимости; текст ячейки сохраняется
    целиком, поэтому его не экранируют.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)

    lines = [_UNPARSED_TITLE, ""]
    for cell in cells:
        lines.append(f"## {cell.cell_id}")
        lines.append(f"- Файл: {cell.file}")
        lines.append(f"- Лист: {cell.sheet or ''}")
        lines.append(f"- Раздел: {cell.section or ''}")
        lines.append(f"- Работа: {cell.work_name or ''}")
        lines.append("")
        lines.append(cell.text)
        lines.append("")

    target.write_text("\n".join(lines), encoding="utf-8")
