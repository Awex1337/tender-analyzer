"""Разбор неразобранных ячеек ВОР через LLM.

Модуль собирает ячеек :class:`tender.extract.base.HardCell` в пакеты, отправляет
их в :class:`tender.llm.client.LLMClient` и превращает ответы в
:class:`tender.schema.Position`. Ячейки, которые модель не разобрала, уходят в
``unparsed`` и могут быть записаны в markdown-отчёт.
"""

from __future__ import annotations

from collections import deque
import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field
from rapidfuzz import fuzz

from tender.llm.client import LLMClient, LLMResponseError, LLMUnavailable, PromptTooLarge
from tender.llm.prompts import load_prompt
from tender.normalize import norm_text
from tender.schema import QTY_UNVERIFIED, Category, Position, SourceRef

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
# Сначала выделяем числа и границы в документе. Поля ответа модели
# участвуют только в сравнении с уже выделенной позицией.
_MEASURE = re.compile(
    r"(?<![\w.])(?<!\d,)(?P<quantity>\d+(?:[^\S\n]\d{3})*(?:[.,]\d+)?)"
    r"\s*(?P<unit>" + _QTY_UNITS + r")(?!\w)", re.I
)
_LIST_NUMBER = re.compile(r"^\s*(?:\d+[.)]|\(\d+\))\s*(?=[^\W\d])")
_BREAK = re.compile(r"[;,\n]\s*(?=(?:\d+[.)]|\(\d+\))?\s*[^\W\d])")
_CONTINUATION = re.compile(
    r"^(?:или|либо|до|на|по|всего|итого|суммарно|количество|кол[.-]?во)\b", re.I
)
_PER_ITEM = re.compile(
    r"\b(?:на\s+(?:один|одну|1\b|единицу|компл\w*|штуку|шт\b)|"
    r"по\s+\d|удельн\w*)", re.I
)
_PARAMETER = re.compile(
    r"\b(?:объ[её]м|[её]мкост|вместимост|масс|вес|длин|ширин|высот|глубин|"
    r"толщин|диаметр|радиус|размер|площад|сечени|мощност|напряжени|"
    r"грузоподъ[её]мност|производительност|расход)\w*\.?"
    r"(?:\s+(?:нетто|брутто|изделия|упаковки|рулона))?$|\b[lvhbd]$", re.I
)
_QTY_LABEL = re.compile(r"\b(?:количество|кол[.-]?во)\s*[:=–—-]?$", re.I)
# Числовой типоразмер после буквенного обозначения в составе названия.
_SIZE_CODE = re.compile(r"\S\s+(?!(?i:от)\s)(?:[A-ZА-ЯЁ]{2,}|[А-ЯЁ][а-яё])\s+\d+(?:[.,]\d+)?$")


def _cell_unit(raw: str | None) -> str | None:
    """Применить одни и те же варианты написания к документу и ответу."""
    word = (raw or "").lower().strip().rstrip(".")
    if word in {"комплект", "комплекта", "комплектов"}:
        return "компл"
    if word in {"штук", "штука", "штуки"}:
        return "шт"
    return fix_unit(raw)


def _fragments(text: str) -> list[str]:
    """Разделить список, сохранив переносы в названии и продолжения количества."""
    parts = []
    start = 0
    for boundary in _BREAK.finditer(text):
        part = text[start:boundary.start()]
        following = text[boundary.end():]
        if _CONTINUATION.match(following):
            continue
        if text[boundary.start()] == ";" or _LIST_NUMBER.match(following) or _MEASURE.search(part):
            parts.append(part)
            start = boundary.end()
    parts.append(text[start:])
    return [_LIST_NUMBER.sub("", part.strip()).strip(" .,;") for part in parts]


def _description(fragment: str, amount: re.Match[str]) -> str | None:
    """Отделить количество от наименования, проверив левую границу числа."""
    prefix = fragment[:amount.start()]
    if not prefix or prefix.endswith("-"):
        return None
    prefix = prefix.rstrip()
    label = _QTY_LABEL.search(prefix)
    if label:
        return prefix[:label.start()].rstrip(" ,")
    # Само по себе тире между числами не отличает количество от конца
    # диапазона. У типоразмера есть обозначение, за ним отдельно считают изделия.
    title = prefix.rstrip(" ,:=–—-")
    if re.search(r"(?:^|[\s=:,])\d+(?:[.,]\d+)?\s*[-–—,]$", prefix):
        if not (_SIZE_CODE.search(title) and _cell_unit(amount["unit"]) == "шт"
                and re.search(r"\s[-–—]$", prefix)):
            return None
    if re.search(r"(?:[+*/×÷−]|\b(?:или|до|по|х|x))$", prefix, re.I):
        return None
    parameter = _PARAMETER.search(title)
    if parameter and (parameter.start() > 0 or _cell_unit(amount["unit"]) != "шт"):
        return None
    return title


def _title_key(text: str) -> str:
    return " ".join(text.casefold().split())


def _source_quantities(text: str) -> dict[str, re.Match[str] | None]:
    """Разобрать ячейку один раз. Повтор названия лишает привязку однозначности."""
    quantities: dict[str, re.Match[str] | None] = {}
    for fragment in _fragments(text):
        measures = list(_MEASURE.finditer(fragment))
        if not measures:
            continue
        amount = measures[-1]
        title = _description(fragment, amount)
        if not title:
            continue
        # У характеристики может не быть подписи. Тогда требуется
        # отдельное указание количества изделий после неё.
        titles = [title]
        for earlier in measures[:-1]:
            prefix = fragment[:earlier.start()]
            before = prefix.rstrip().rstrip(":=–—-").rstrip()
            parameter = _PARAMETER.search(before)
            ends_title = len(measures) == 2 and title == fragment[:earlier.end()]
            if not parameter:
                separator = fragment[earlier.end():amount.start()].strip()
                if not (
                    ends_title and before and prefix[-1].isspace() and before == prefix.rstrip()
                    and _cell_unit(earlier["unit"]) not in {"шт", "компл"}
                    and _cell_unit(amount["unit"]) == "шт"
                    and (separator in {"—", "–", "-"} or _QTY_LABEL.fullmatch(separator))
                ):
                    break
            # «Длина 1 м – 2 м» может быть диапазоном.
            if (_cell_unit(earlier["unit"]) == _cell_unit(amount["unit"])
                    and not _QTY_LABEL.search(fragment[:amount.start()].rstrip())):
                break
            if ends_title:
                titles.append((before[:parameter.start()] if parameter else before).rstrip(" ,"))
        else:
            complete = amount.end() == len(fragment) and not _PER_ITEM.search(fragment)
            for candidate in titles:
                key = _title_key(candidate)
                quantities[key] = amount if complete and key not in quantities else None
    return quantities


def _confirmed_quantity(pos: CellPos, quantities: dict[str, re.Match[str] | None]) -> bool:
    """Сопоставить позицию с готовой записью, не сдвигая границ числа или марки."""
    if pos.quantity is None or not pos.name.strip():
        return False
    name = _title_key(pos.name)
    mark = _title_key(pos.mark or "")
    keys = [name]
    if mark:
        keys = [f"{name} {mark}", f"{name}, {mark}"]
        if mark in name:
            keys.append(name)
    matches = [quantities[key] for key in keys if key in quantities]
    if len(matches) != 1 or matches[0] is None:
        return False
    amount = matches[0]
    value = float("".join(amount["quantity"].split()).replace(",", "."))
    return value == pos.quantity and (
        not pos.unit or _cell_unit(pos.unit) == _cell_unit(amount["unit"])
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
        unit=_cell_unit(pos.unit),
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
        flags=[QTY_UNVERIFIED] if pos.quantity is not None and not confirmed else [],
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

    quantities = _source_quantities(cell.text)
    for pos in answer.positions:
        if not _check_name(pos, cell):
            result.warnings.append(
                f"ячейка {answer.cell_id}: позиция «{pos.name}» не найдена "
                "в тексте ячейки, отброшена"
            )
            continue
        confirmed = _confirmed_quantity(pos, quantities)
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

    pending = deque(make_batches(cells))
    while pending:
        batch = pending.popleft()
        user = "".join(format_cell(cell) for cell in batch)
        try:
            answer = llm.extract_json(system, user, CELLS_SCHEMA, CellsAnswer)
        except LLMUnavailable as error:
            result.warnings.append(f"LLM недоступен: {error}")
            result.unparsed.extend(batch)
            result.unparsed.extend(cell for later in pending for cell in later)
            break
        except (PromptTooLarge, LLMResponseError) as error:
            if isinstance(error, PromptTooLarge) and error.state.retry(pending, batch):
                continue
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
