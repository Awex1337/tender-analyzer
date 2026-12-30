"""Общая привязка строк расчётной книги к объектам при импорте и сравнении."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from xml.etree import ElementTree

from openpyxl.utils import get_column_letter
from openpyxl.worksheet.cell_range import CellRange

from tender.schema import Position

# Заголовки листа «Мат» в книге, которую выгружает сама программа: таблица с колонки A.
RESULT_HEADERS = ("№", "Наименование", "Единица", "Количество", "Цена", "Примечание")

# Дополнительные графы храним с адресом колонки, заголовком и типом значения.
type Cells = tuple[tuple[str, str, str, str], ...]


@dataclass(frozen=True)
class SiteSource:
    ref: str
    raw: str
    cached: str | None = None

    @property
    def value(self) -> str:
        return (self.cached or self.raw).strip()


@dataclass(frozen=True)
class SheetIssue:
    reason: str
    row: int | None = None
    cells: Cells = ()


NUMBER_HEADERS = {"№", "№ п/п", "номер", "п/п"}
QTY_TITLE = re.compile(r"кол(?:ичество|-?во|\.)(?:,? ед\.?)?", re.I)
_SITE = re.compile(r"^объект(?:\b|(?=_))", re.I)


def _has_site_name(value: str) -> bool:
    """Служебное слово, знаки и заполнители сами по себе не задают объект."""
    designation = _SITE.sub("", value.strip(), count=1)
    return any(char.isalnum() for char in designation)


def source_cells(values: dict[int, Any], headers: dict[int, str]) -> Cells:
    return tuple(
        (get_column_letter(i), headers.get(i, ""), type(v).__name__, str(v))
        for i, v in sorted(values.items())
    )


def _merged_ranges(sheet: Any) -> dict[int, list[CellRange]]:
    """У листа read_only нет merged_cells. Читаем только ссылки без развёртки диапазонов."""
    ranges = {}
    with sheet._get_source() as source:
        for _, element in ElementTree.iterparse(source):
            if element.tag.endswith("}mergeCell"):
                span = CellRange(element.attrib["ref"])
                ranges.setdefault(span.min_row, []).append(span)
            element.clear()
    return ranges


def _merged_sites(
    spans: list[CellRange], headers: dict[int, str], values: dict[int, Any],
    by_row: dict[int, Position], issues: list[SheetIssue],
    active: dict[int, tuple[int, Any, SiteSource]], cells: tuple,
) -> int:
    """Активировать корректные диапазоны и вернуть последнюю строку спорных."""
    blocked_until = 0
    for span in spans:
        for col, title in headers.items():
            if not (_SITE.match(title) and span.min_col <= col <= span.max_col):
                continue
            top, bottom = span.min_row, span.max_row
            if (
                span.min_col != span.max_col or not _has_site_name(str(values.get(col, "")))
                or cells[col - 1].data_type in ("f", "e")
                or col in active and top <= active[col][0]
                or bottom - top + 1 > len(by_row)
                or any(i not in by_row for i in range(top, bottom + 1))
            ):
                blocked_until = max(blocked_until, bottom)
                issues.append(SheetIssue(
                    f"Неясна принадлежность к объекту в объединении {span}.",
                    top, source_cells(values, headers),
                ))
                continue
            active[col] = bottom, values[col], SiteSource(str(span), str(values[col]))
    return blocked_until


def _row_site(
    n: int, headers: dict[int, str], values: dict[int, Any],
    active: dict[int, tuple[int, Any, SiteSource]], issues: list[SheetIssue],
    cells: tuple, source: SiteSource | None,
) -> SiteSource | None:
    """Согласовать заголовок и графы объекта, учитывая границы объединений."""
    for col, title in headers.items():
        if not _SITE.match(title):
            continue
        if col <= len(cells) and cells[col - 1].data_type in ("f", "e"):
            issues.append(SheetIssue(
                "Нельзя подтвердить объект по формуле или ошибке в графе объекта.",
                n, source_cells(values, headers),
            ))
            continue
        if col in active and n <= active[col][0]:
            _, value, merged = active[col]
            if col in values and values[col] != value:
                issues.append(SheetIssue(
                    f"Разные объекты внутри {merged.ref}.", n, source_cells(values, headers)
                ))
            values.setdefault(col, value)
            candidate = merged
        elif col in values:
            candidate = SiteSource(f"{get_column_letter(col)}{n}", str(values[col]))
        else:
            continue
        if not _has_site_name(candidate.value):
            issues.append(SheetIssue(
                f"Не заполнено обозначение объекта в {candidate.ref}.",
                n, source_cells(values, headers),
            ))
            continue
        if source and source.value != candidate.value:
            issues.append(SheetIssue(
                "Указаны разные объекты для одной позиции.", n, source_cells(values, headers)
            ))
        source = source or candidate
    return None if issues else source


@dataclass(frozen=True)
class SiteRow:
    position: Position
    source: SiteSource | None
    headers: dict[int, str]
    values: dict[int, Any]
    cells: tuple
    own: bool


def site_rows(
    sheet: Any, original: Any, positions: list[Position], issues: list[SheetIssue]
) -> Iterator[SiteRow]:
    """Дополнить позиции объектом, сохранив исходные ячейки для проверки структуры."""
    by_row = {p.sources[0].row: p for p in positions}
    merges = _merged_ranges(original)
    active = {}
    blocked_until = 0
    headers: dict[int, str] = {}
    own = False
    site = None
    results = sheet.iter_rows(max_col=3, values_only=True)
    for n, (cells, cached) in enumerate(zip(original.iter_rows(), results, strict=True), 1):
        values = {i: c.value for i, c in enumerate(cells, 1) if c.value not in (None, "")}
        if not values and n not in merges and n not in by_row:
            continue
        if n == 1:
            first = tuple(values.get(i) for i in range(1, 7))
            own = first == RESULT_HEADERS
            if first[:4] == RESULT_HEADERS[:4] and not own:
                issues.append(SheetIssue("Неизвестный вариант шапки выгрузки.", n, source_cells(values, {})))
        num = 1 if own else 2
        name = str(values.get(num + 1, "")).strip()
        unit, quantity = values.get(num + 2), values.get(num + 3)
        header_row = False
        if name.lower().startswith(("наименован", "название")) and (
            num not in values or str(values[num]).lower() in NUMBER_HEADERS
        ):
            if QTY_TITLE.fullmatch(str(quantity).strip()) and n not in by_row:
                headers = {i: str(v).strip() for i, v in values.items()}
                header_row = True
            elif quantity is not None or unit is not None:
                issues.append(SheetIssue("Неизвестная шапка таблицы.", n, source_cells(values, {})))
        site_issues = []
        if n in merges:
            end = _merged_sites(merges[n], headers, values, by_row, site_issues, active, cells)
            blocked_until = max(blocked_until, end)
        p = by_row.get(n)
        if p is None:
            issues.extend(site_issues)
            if header_row or not values:
                continue
            if name.lower().startswith("итого") and num not in values and unit is None:
                continue
            if name and unit is None and quantity is None:
                cell = cells[num]
                formula = cell.data_type == "f"
                result = cached[num] if formula else name
                title = result.strip() if isinstance(result, str) else ""
                marker = _SITE.match(title)
                if marker or formula or cell.data_type == "e":
                    # Номер допустим у заголовка, но сам по себе объект не задаёт.
                    valid_number = num not in values or re.fullmatch(
                        r"\d+[.)]?", str(values[num]).strip()
                    )
                    if (
                        marker and _has_site_name(title)
                        and cell.data_type != "e" and valid_number
                        and values.keys() <= {num, num + 1}
                    ):
                        site = SiteSource(cell.coordinate, str(cell.value), result if formula else None)
                    else:
                        issues.append(SheetIssue(
                            f"Нельзя определить объект или раздел по заголовку {cell.coordinate}.",
                            n, source_cells(values, headers),
                        ))
                        site = None
                    continue
                if len(values) == 1:
                    continue  # группа или подзаголовок
            # В частности, загрузчик может принять «количество уточняется»
            # за шапку. В эталон строку не добавляем, решение отдаём владельцу.
            issues.append(SheetIssue(
                "Строка не вошла в перечень, проверьте структуру.", n, source_cells(values, headers)
            ))
            continue

        source = _row_site(n, headers, values, active, site_issues, cells, site)
        issues.extend(site_issues)
        # Диагностика хранится у начала диапазона, запрет наследования действует до конца.
        if n <= blocked_until:
            source = None
        if source:
            p.site = source.value or None
        yield SiteRow(p, source, headers, values, cells, own)
