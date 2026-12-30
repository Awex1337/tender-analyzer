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
from openpyxl.utils import get_column_letter

from tender.gold import RESULT_HEADERS, mat_sheets, read_gold_sheet
from tender.normalize import exact_unit
from tender.schema import Position

# Дополнительные графы храним с адресом колонки, заголовком и типом значения.
type Cells = tuple[tuple[str, str, str, str], ...]


@dataclass(frozen=True)
class BookRow:
    position: Position
    extra: Cells = ()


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

    @property
    def usable(self) -> bool:
        return self.readable and len(self.sheets) == 1 and self.exclusion is None

    @property
    def auxiliary(self) -> bool:
        return self.readable and not self.sheets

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
_SITE = re.compile(r"объект\b", re.I)


def _cells(values: dict[int, Any], headers: dict[int, str]) -> Cells:
    return tuple(
        (get_column_letter(i), headers.get(i, ""), type(v).__name__, str(v))
        for i, v in values.items()
    )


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
    positions = read_gold_sheet(sheet, original, filename)
    by_row = {p.sources[0].row: p for p in positions}
    rows, issues, warnings = [], [], []
    headers: dict[int, str] = {}
    own = False
    site = None
    for n, cells in enumerate(original.iter_rows(), 1):
        values = {i: c.value for i, c in enumerate(cells, 1) if c.value not in (None, "")}
        if not values:
            continue
        if n == 1:
            first = tuple(values.get(i) for i in range(1, 7))
            own = first == RESULT_HEADERS
            if first[:4] == RESULT_HEADERS[:4] and not own:
                issues.append(SheetIssue("Неизвестный вариант шапки выгрузки.", n, _cells(values, {})))
        num = 1 if own else 2
        name = str(values.get(num + 1, "")).strip()
        unit, quantity = values.get(num + 2), values.get(num + 3)
        if name.lower().startswith(("наименован", "название")) and (
            num not in values or str(values[num]).lower() in _NUMBER_HEADERS
        ):
            if _QTY_TITLE.fullmatch(str(quantity).strip()) and n not in by_row:
                headers = {i: str(v).strip() for i, v in values.items()}
                continue
            if quantity is not None or unit is not None:
                issues.append(SheetIssue("Неизвестная шапка таблицы.", n, _cells(values, {})))

        p = by_row.get(n)
        if p is None:
            if name.lower().startswith("итого") and num not in values and unit is None:
                continue
            if name and unit is None and quantity is None and num not in values:
                if _SITE.match(name):
                    site = name
                if len(values) == 1:
                    continue  # группа или подзаголовок
            # В частности, загрузчик может принять «количество уточняется»
            # за шапку. В эталон строку не добавляем, решение отдаём владельцу.
            issues.append(SheetIssue(
                "Строка не вошла в перечень, проверьте структуру.", n, _cells(values, headers)
            ))
            continue

        if site:
            p.site = site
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
        rows.append(BookRow(p, _extra(values, headers, own)))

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
    readable = True
    try:
        with (
            closing(openpyxl.load_workbook(BytesIO(data), read_only=True, data_only=True,
                                           keep_links=False)) as book,
            closing(openpyxl.load_workbook(BytesIO(data), read_only=True,
                                           keep_links=False)) as originals,
        ):
            for name in mat_sheets(book.sheetnames):
                try:
                    sheets.append(_inspect(book[name], originals[name], path.name))
                except Exception as error:  # повреждение одного листа не скрывает остальные
                    readable = False
                    issue = SheetIssue(f"Не удалось прочитать лист ({type(error).__name__}).")
                    sheets.append(MaterialSheet(name, issues=(issue,)))
    except Exception as error:
        return BookAnalysis(path, digest, exclusion=f"Не удалось открыть книгу ({type(error).__name__}).")

    reason = None
    if not sheets:
        reason = "Нет подходящего листа «Мат»."
    elif len(sheets) > 1:
        reason = "Несколько листов «Мат». Нужно уточнить состав расчёта."
    elif sheets[0].issues:
        reason = sheets[0].issues[0].reason
    return BookAnalysis(path, digest, readable, tuple(sheets), reason)
