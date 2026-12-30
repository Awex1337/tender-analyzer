"""Проверка расчётной книги в памяти. Не ищет тендер и не записывает эталон."""

from __future__ import annotations

import hashlib
import re
from contextlib import closing
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any

import openpyxl

from tender.gold import RESULT_HEADERS, mat_sheets, read_gold_sheet
from tender.gold_sites import (
    NUMBER_HEADERS, QTY_TITLE, Cells, SheetIssue, SiteSource, source_cells, site_rows,
)
from tender.normalize import exact_unit
from tender.schema import Position

@dataclass(frozen=True)
class BookRow:
    position: Position
    extra: Cells = ()
    site_source: SiteSource | None = None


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
_UNIT_TITLE = re.compile(r"(?:ед(?:иниц[аы]?|[-.]?ца)?\.?(?:\s*изм(?:ер(?:ения)?)?\.?)?|еи)", re.I)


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
        quantities = [i for i, t in titles.items() if QTY_TITLE.fullmatch(t)]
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
        evidence.append(SheetIssue("Возможная позиция материалов.", n, source_cells(values, header)))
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
        if QTY_TITLE.fullmatch(str(row[4]).strip()) and (
            str(row[2]).strip().lower().startswith(("наименован", "название"))
            or str(row[1]).strip().lower() in NUMBER_HEADERS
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
        issues.append(SheetIssue(reason, n, source_cells(values, headers)))
    return tuple(sorted(issues, key=lambda issue: issue.row not in invalid))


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
            title.lower() in NUMBER_HEADERS or not title and str(value).strip().isdigit()
        ):
            continue
        if _is_price(i, title, value, own):
            continue
        if i == note and isinstance(value, str) and (
            title.lower() in {"", "примечание"} or _PRICE.fullmatch(title)
        ):
            continue  # текст уже в Position.note
        extra[i] = value
    return source_cells(extra, headers)


def _inspect(sheet: Any, original: Any, filename: str) -> MaterialSheet:
    layout_issues = _unit_issues(original)
    if layout_issues:
        return MaterialSheet(sheet.title, issues=layout_issues)
    positions = read_gold_sheet(sheet, original, filename)
    rows, issues, warnings = [], [], []
    headers = {}
    for row in site_rows(sheet, original, positions, issues):
        p, headers, values, own = row.position, row.headers, row.values, row.own
        n = p.sources[0].row
        num = 1 if own else 2
        unit = values.get(num + 2)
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
            i != num + 3 and row.cells[i - 1].data_type in ("f", "e")
            and not _is_price(i, headers.get(i, ""), value, own)
            for i, value in values.items() if i <= len(row.cells)
        ):
            issues.append(SheetIssue(
                "Проверьте единицу, ошибки и формулы вне графы количества.",
                n, source_cells(values, headers),
            ))
        rows.append(BookRow(p, _extra(values, headers, own), row.source))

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
