"""Проверка расчётной книги в памяти. Не ищет тендер и не записывает эталон."""

from __future__ import annotations

import hashlib
import re
from contextlib import closing
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

import openpyxl
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.cell_range import CellRange

from tender.gold import RESULT_HEADERS, mat_sheets, read_gold_sheet
from tender.normalize import exact_unit
from tender.schema import Position

# Дополнительные графы храним с адресом колонки, заголовком и типом значения.
type Cells = tuple[tuple[str, str, str, str], ...]


@dataclass(frozen=True)
class SiteSource:
    ref: str
    raw: str
    cached: str | None = None


@dataclass(frozen=True)
class BookRow:
    position: Position
    extra: Cells = ()
    site_source: SiteSource | None = None


@dataclass(frozen=True)
class SheetIssue:
    reason: str
    row: int | None = None
    cells: Cells = ()


@dataclass(frozen=True)
class MaterialSheet:
    name: str
    rows: tuple[BookRow, ...] = ()
    issues: tuple[SheetIssue, ...] = ()  # препятствуют полному сравнению
    warnings: tuple[str, ...] = ()

    @property
    def quantities(self) -> int:
        return sum(r.position.quantity is not None for r in self.rows)

    @property
    def units(self) -> int:
        return sum(bool(r.position.unit_raw) for r in self.rows)


@dataclass(frozen=True)
class BookAnalysis:
    path: Path
    sha256: str | None = None
    readable: bool = False
    sheets: tuple[MaterialSheet, ...] = ()
    exclusion: str | None = None
    possible_materials: tuple[MaterialSheet, ...] = ()

    @property
    def usable(self) -> bool:
        return self.readable and len(self.sheets) == 1 and self.exclusion is None

    @property
    def auxiliary(self) -> bool:
        return self.readable and not self.sheets and not self.possible_materials

    @property
    def rows(self) -> tuple[BookRow, ...]:
        """При нескольких листах позиции доступны отдельно, без объединения."""
        return self.sheets[0].rows if len(self.sheets) == 1 else ()


_PRICE = re.compile(
    r"(?:цена|стоимость|сумма(?=.*(?:руб|₽|ндс)))(?: за (?:единицу|ед\.?))?(?: (?:с|без) ндс)?"
    r"(?:,? ?(?:руб\.?|₽))?", re.I
)
_MONEY = re.compile(r"[+-]?\d[\d\s]*(?:[.,]\d+)?\s*(?:руб\.?|₽)", re.I)
_PRICE_NUMBER = re.compile(r"[+-]?\d[\d\s]*(?:[.,]\d+)?")
_NUMBER_HEADERS = {"№", "№ п/п", "номер", "п/п"}
_QTY_TITLE = re.compile(r"кол(?:ичество|-?во|\.)(?:,? ед\.?)?", re.I)
_UNIT_TITLE = re.compile(r"(?:ед(?:иниц[аы]?|[-.]?ца)?\.?(?:\s*изм(?:ер(?:ения)?)?\.?)?|еи)", re.I)
_SITE = re.compile(r"объект\b", re.I)


def _cells(values: dict[int, Any], headers: dict[int, str]) -> Cells:
    return tuple(
        (get_column_letter(i), headers.get(i, ""), type(v).__name__, str(v))
        for i, v in sorted(values.items())
    )


def _possible_materials(sheet: Any) -> MaterialSheet | None:
    """Без «Мат» ищем признаки таблицы, но не импортируем незнакомый лист."""
    sheet.reset_dimensions()
    header = {}
    evidence = []
    columns = None
    hint = bool(re.search(r"материал|оборудован", sheet.title, re.I))
    for n, cells in enumerate(sheet.iter_rows(values_only=True), 1):
        values = {i: v for i, v in enumerate(cells, 1) if v not in (None, "")}
        titles = {i: str(v).strip() for i, v in values.items()}
        names = [i for i, t in titles.items() if t.lower().startswith(("наименован", "название"))]
        units = [i for i, t in titles.items() if _UNIT_TITLE.fullmatch(t)]
        quantities = [i for i, t in titles.items() if _QTY_TITLE.fullmatch(t)]
        if names and units and quantities:
            header = titles
            columns = names[0], units[0], quantities[0]
            continue
        if columns:
            name, unit, qty = columns
            if not (titles.get(unit) or titles.get(qty)):
                continue
        else:
            if len(values) == 1 and re.match(r"материал|оборудован", next(iter(titles.values())), re.I):
                hint = True
            # Без шапки проверяем соседние графы названия, единицы и количества.
            name = next((
                i - 1 for i, t in titles.items()
                if exact_unit(t) and isinstance(values.get(i - 1), str)
                and re.match(r"[=+\-\d]", titles.get(i + 1, ""))
            ), None)
        if name is None or not isinstance(values.get(name), str) or not titles[name]:
            continue
        if titles[name].lower().startswith("итого"):
            continue
        evidence.append(SheetIssue("Возможная позиция материалов.", n, _cells(values, header)))
    # Одна строка без шапки и иных признаков встречается и в справках.
    if evidence and (header or hint or len(evidence) >= 2):
        return MaterialSheet(sheet.title, issues=tuple(evidence))
    return None


def _unit_issues(original: Any) -> tuple[SheetIssue, ...]:
    """Проверяем назначение D до обработки значений общим загрузчиком."""
    original.reset_dimensions()
    invalid = set()
    for n, row in enumerate(original.iter_rows(max_col=6, values_only=True), 1):
        if n == 1 and row == RESULT_HEADERS:
            return ()  # у выгрузки своя проверенная шапка A–F
        if _QTY_TITLE.fullmatch(str(row[4]).strip()) and (
            str(row[2]).strip().lower().startswith(("наименован", "название"))
            or str(row[1]).strip().lower() in _NUMBER_HEADERS
        ) and not _UNIT_TITLE.fullmatch(str(row[3]).strip()):
            invalid.add(n)
    if not invalid:
        return ()

    # При неподдерживаемой шапке показываем исходные строки целиком, не
    # подставляя в Position.unit марку или характеристику из графы D.
    issues = []
    headers = {}
    for n, row in enumerate(original.iter_rows(values_only=True), 1):
        values = {i: v for i, v in enumerate(row, 1) if v is not None}
        if not values:
            continue
        if n in invalid:
            headers = {i: str(v).strip() for i, v in values.items()}
            reason = f"Неподдерживаемая структура. В D{n} ожидается заголовок единицы измерения."
        else:
            reason = "Строка листа с неподдерживаемой структурой."
        issues.append(SheetIssue(reason, n, _cells(values, headers)))
    return tuple(sorted(issues, key=lambda issue: issue.row not in invalid))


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
    active: dict[int, tuple[int, Any, SiteSource]],
) -> None:
    """Только вертикальные диапазоны в графе объекта без разрывов между позициями."""
    for span in spans:
        for col, title in headers.items():
            if not (_SITE.match(title) and span.min_col <= col <= span.max_col):
                continue
            top, bottom = span.min_row, span.max_row
            if (
                span.min_col != span.max_col or not str(values.get(col, "")).strip()
                or col in active and top <= active[col][0]
                or bottom - top + 1 > len(by_row)
                or any(i not in by_row for i in range(top, bottom + 1))
            ):
                issues.append(SheetIssue(
                    f"Неясна принадлежность к объекту в объединении {span}.",
                    top, _cells(values, headers),
                ))
                continue
            active[col] = bottom, values[col], SiteSource(str(span), str(values[col]))


def _row_site(
    n: int, headers: dict[int, str], values: dict[int, Any],
    active: dict[int, tuple[int, Any, SiteSource]], issues: list[SheetIssue],
) -> SiteSource | None:
    """Уточнить объект по отдельной графе и учесть его в дополнительных данных."""
    source = None
    for col, title in headers.items():
        if not _SITE.match(title):
            continue
        if col in active and n <= active[col][0]:
            _, value, merged = active[col]
            if col in values and values[col] != value:
                issues.append(SheetIssue(
                    f"Разные объекты внутри {merged.ref}.", n, _cells(values, headers)
                ))
            values.setdefault(col, value)
            source = merged
        elif col in values:
            source = SiteSource(f"{get_column_letter(col)}{n}", str(values[col]))
    return source


def _is_price(i: int, title: str, value: Any, own: bool) -> bool:
    if _PRICE.fullmatch(title):
        return bool(
            type(value) in (float, int) or str(value).startswith("=")
            or _PRICE_NUMBER.fullmatch(str(value)) or _MONEY.fullmatch(str(value))
        )
    # В стандартной I без заголовка число — цена, текст может быть примечанием.
    if not own and i == 9 and not title:
        return type(value) in (float, int) or bool(_MONEY.fullmatch(str(value)))
    return False


def _extra(values: dict[int, Any], headers: dict[int, str], own: bool) -> Cells:
    """Убираем только известные поля и опознанные цены."""
    number, note = (1, 6) if own else (2, 9)
    extra = {}
    for i, value in values.items():
        title = headers.get(i, "")
        if number < i <= number + 3:
            continue  # наименование, единица, количество уже в Position
        if i == number and (
            title.lower() in _NUMBER_HEADERS or not title and str(value).strip().isdigit()
        ):
            continue
        if _is_price(i, title, value, own):
            continue
        if i == note and isinstance(value, str) and (
            title.lower() in {"", "примечание"} or _PRICE.fullmatch(title)
        ):
            continue  # текст уже в Position.note
        extra[i] = value
    return _cells(extra, headers)


def _inspect(sheet: Any, original: Any, filename: str) -> MaterialSheet:
    layout_issues = _unit_issues(original)
    if layout_issues:
        return MaterialSheet(sheet.title, issues=layout_issues)
    positions = read_gold_sheet(sheet, original, filename)
    by_row = {p.sources[0].row: p for p in positions}
    merges = _merged_ranges(original)
    active = {}
    rows, issues, warnings = [], [], []
    headers: dict[int, str] = {}
    own = False
    site = None
    results = sheet.iter_rows(max_col=3, values_only=True)
    for n, (cells, cached) in enumerate(zip(original.iter_rows(), results, strict=True), 1):
        values = {i: c.value for i, c in enumerate(cells, 1) if c.value not in (None, "")}
        if not values and n not in merges:
            continue
        if n == 1:
            first = tuple(values.get(i) for i in range(1, 7))
            own = first == RESULT_HEADERS
            if first[:4] == RESULT_HEADERS[:4] and not own:
                issues.append(SheetIssue("Неизвестный вариант шапки выгрузки.", n, _cells(values, {})))
        num = 1 if own else 2
        name = str(values.get(num + 1, "")).strip()
        unit, quantity = values.get(num + 2), values.get(num + 3)
        header_row = False
        if name.lower().startswith(("наименован", "название")) and (
            num not in values or str(values[num]).lower() in _NUMBER_HEADERS
        ):
            if _QTY_TITLE.fullmatch(str(quantity).strip()) and n not in by_row:
                headers = {i: str(v).strip() for i, v in values.items()}
                header_row = True
            elif quantity is not None or unit is not None:
                issues.append(SheetIssue("Неизвестная шапка таблицы.", n, _cells(values, {})))
        if n in merges:
            _merged_sites(merges[n], headers, values, by_row, issues, active)
        if header_row or not values:
            continue

        p = by_row.get(n)
        if p is None:
            if name.lower().startswith("итого") and num not in values and unit is None:
                continue
            if name and unit is None and quantity is None and num not in values:
                cell = cells[num]
                if cell.data_type in ("f", "e"):
                    result = cached[num]
                    if cell.data_type == "f" and isinstance(result, str) and _SITE.match(result.strip()):
                        site = SiteSource(cell.coordinate, str(cell.value), result)
                    else:
                        issues.append(SheetIssue(
                            f"Нельзя определить объект или раздел по заголовку {cell.coordinate}.",
                            n, _cells(values, headers),
                        ))
                        site = None
                elif _SITE.match(name):
                    site = SiteSource(cell.coordinate, str(cell.value))
                if len(values) == 1:
                    continue  # группа или подзаголовок
            # В частности, загрузчик может принять «количество уточняется»
            # за шапку. В эталон строку не добавляем, решение отдаём владельцу.
            issues.append(SheetIssue(
                "Строка не вошла в перечень, проверьте структуру.", n, _cells(values, headers)
            ))
            continue

        # Загрузчик сохраняет текст в I даже при явно подписанной графе цены.
        if not own and p.note and _is_price(9, headers.get(9, ""), p.note, own):
            p.note = None
        info = p.sources[0].gold_quantity
        if info.warning:
            warnings.append(f"{info.cell} — {info.warning}")
        if not p.unit_raw:
            warnings.append(f"Строка {n} — единица не указана")
        # Для количеств результат формулы проверил загрузчик. В прочих
        # значимых графах нельзя приравнивать совпадающий текст формул.
        if (unit is not None and not isinstance(unit, str)) or any(
            i != num + 3 and cells[i - 1].data_type in ("f", "e")
            and not _is_price(i, headers.get(i, ""), value, own)
            for i, value in values.items()
        ):
            issues.append(SheetIssue(
                "Проверьте единицу, ошибки и формулы вне графы количества.",
                n, _cells(values, headers),
            ))
        column_site = _row_site(n, headers, values, active, issues)
        source = site or column_site
        if source:
            p.site = (source.cached or source.raw).strip()
        rows.append(BookRow(p, _extra(values, headers, own), source))

    if not rows:
        issues.append(SheetIssue("Нет позиций в поддерживаемых графах листа материалов."))
    elif not headers and not any(
        p.quantity is not None or exact_unit(p.unit_raw) for p in positions
    ):
        issues.append(SheetIssue("Не распознаны шапка, количества и единицы таблицы."))
    return MaterialSheet(sheet.title, tuple(rows), tuple(issues), tuple(warnings))


def analyze_book(path: Path) -> BookAnalysis:
    """Хеш и обе версии ячеек получаем из одного снимка файла."""
    try:
        data = path.read_bytes()
    except OSError:
        return BookAnalysis(path, exclusion="Не удалось прочитать файл.")
    digest = hashlib.sha256(data).hexdigest()
    if path.suffix.lower() not in {".xlsx", ".xlsm"}:
        return BookAnalysis(path, digest, exclusion="Поддерживаются только XLSX и XLSM.")
    if not data:
        return BookAnalysis(path, digest, exclusion="Файл пуст.")
    sheets = []
    possible = []
    readable = True
    try:
        with (
            closing(openpyxl.load_workbook(BytesIO(data), read_only=True, data_only=True,
                                           keep_links=False)) as book,
            closing(openpyxl.load_workbook(BytesIO(data), read_only=True,
                                           keep_links=False)) as originals,
        ):
            names = mat_sheets(book.sheetnames)
            if not names:
                for sheet in originals.worksheets:
                    candidate = _possible_materials(sheet)
                    if candidate:
                        possible.append(candidate)
            for name in names:
                try:
                    sheets.append(_inspect(book[name], originals[name], path.name))
                except Exception as error:  # повреждение одного листа не скрывает остальные
                    readable = False
                    issue = SheetIssue(f"Не удалось прочитать лист ({type(error).__name__}).")
                    sheets.append(MaterialSheet(name, issues=(issue,)))
    except Exception as error:
        return BookAnalysis(path, digest, exclusion=f"Не удалось открыть книгу ({type(error).__name__}).")

    reason = None
    if possible:
        titles = ", ".join(f"«{s.name}»" for s in possible)
        reason = f"Нет листа «Мат», но обнаружены признаки перечня материалов на листах {titles}."
    elif not sheets:
        reason = "Нет подходящего листа «Мат»."
    elif len(sheets) > 1:
        reason = "Несколько листов «Мат». Нужно уточнить состав расчёта."
    elif sheets[0].issues:
        reason = sheets[0].issues[0].reason
    return BookAnalysis(path, digest, readable, tuple(sheets), reason, tuple(possible))
