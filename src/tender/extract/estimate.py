"""Работы и машины из локальных смет: книга Excel, PDF и Word.

Локальная смета устроена одинаково во всех сметных программах: у позиции есть номер, шифр
расценки, название, единица и количество, а под ней идут затраты труда, машины, материалы,
накладные расходы и итоги. Что стоит в позиции, говорит шифр: у расценки (ГЭСН, ФЕР, ТЕР)
это работа, у цены ресурса (ФСБЦ, ФССЦ, ТЦ, прайс-лист) — оборудование или материал.

Оборудование и материалы сметы повторяют спецификации, поэтому получают пометку
``estimate_supply``: в перечень такая строка не идёт, но в «Не вошло» видна.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

import openpyxl
import pdfplumber
from docx import Document

from tender.extract.base import ExtractResult, LeftRow, LeftSheet, MachineItem, WorkItem, job_unit, snippet
from tender.extract.left_rows import UNREAD_TABLE, left_row
from tender.ingest.docx_grid import grid_rows
from tender.ingest.inventory import DocumentRecord
from tender.normalize import norm_text
from tender.pdf.layout import fix_mojibake
from tender.pdf.quantity_rows import is_unit
from tender.pdf.table import join_lines
from tender.schema import ESTIMATE_SUPPLY, Position, SourceRef
from tender.work_words import JobKind, is_priced_work, name_kind, title_kind

__all__ = ["CodeKind", "EstimateReader", "Row", "clean_name", "code_kind", "extract"]

#: Сколько граф читать на листе Excel: дальше стоят служебные копии текста.
_MAX_COLUMNS = 30
#: Сколько строк после шапки может занимать её продолжение.
_HEADER_ROWS = 5
#: Насколько точка внутри таблицы PDF может отстоять от её рамки, в пунктах.
_EDGE = 1.0
#: Сколько места под последней линией таблицы уже считается строкой, в пунктах.
_GAP = 6.0

_UNREAD = "локальная смета не прочитана: не нашлось таблицы с шифром, названием и количеством"
_HIDDEN = "скрытый лист Excel со сметой: работы из него не взяты, проверьте, нужен ли он"
_UNREAD_FILE = "в файле сметы не нашлось ни одной строки с шифром и количеством, проверьте его"
_UNREAD_TABLE = "есть строки с шифрами расценок, но шапка таблицы не узнана: работы отсюда не взяты"
_NO_CODE = "строка сметы без шифра: неясно, работа это или материал"
_NO_AMOUNT = "строка сметы, в которой количество не записано числом"
_NO_TEXT = "страница сметы без текста, работы с неё не прочитаны"

_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*\.?(?:\s*[^\W\d_*]{1,3}\.?|\s*\*)?")
_QUANTITY_RE = re.compile(r"[-–−]?\s*\d[\d\s]*(?:[.,]\d+)?")
_SMALL_RE = re.compile(r"-?\d+(?:[.,]\d+)?e-?\d+", re.IGNORECASE)
_TITLE_RE = re.compile(
    r"локальн\w*\s+(?:ресурсн\w*\s+)?(?:сметн\w*\s+расч[её]т|смет)", re.IGNORECASE
)
_SECTION_RE = re.compile(r"(?:под)?раздел\b\s*[\d№]", re.IGNORECASE)
#: Одинокие строки сметы, которые подзаголовком не являются.
_SERVICE_RE = re.compile(
    r"[\[(]|итог|всего|в\s*т\.?\s*ч|в том числе|справочно|составил|проверил|тч\W|техническая часть|фот\b|объ[её]м\s*="
    r"|количество\s*=|производство работ|страниц|лист\s|форма\s|приложение\s",
    re.IGNORECASE,
)

#: Затраты под позицией: их строка не продолжает название и сама по себе не нужна.
_COST_RE = re.compile(
    r"(?:от|эм|м|мр|отм|зт|зтм|зпм|озп|нр|сп|фот|материалы|материальные ресурсы)(?:\W.*)?"
    r"|(?:в\s*т\.?\s*ч|затраты труда|оплата труда|средний разряд|эксплуатация машин|накладные|сметная прибыль"
    r"|вспомогательные|прямые затраты).*",
    re.IGNORECASE | re.DOTALL,
)
#: Единицы, в которых меряют труд и деньги, а не объём.
_COST_UNIT_RE = re.compile(r"%|чел|руб|тыс\.?\s*руб", re.IGNORECASE)
#: Полный номер расценки: дальше в графе шифра может стоять только номер затраты.
_FULL_CODE_RE = re.compile(r"-\d{2,}$")
_PRICED_CELL_RE = re.compile(r"\d{2}-\d{2}")

# Хвост названия: поправки к расценке, расчёт объёма, накладные расходы.
_TAIL_RE = re.compile(
    r"\s*\((?:приказ|мдс|прил\w*|письмо|постановлени\w*|\d+\s*\((?:от|озп|пз)|от\s*=|озп\s*=|пз\s*=|эм\s*=|мат\s*=)"
    r"|\s*(?:количество|объ[её]м(?:\s+работ)?)\s*="
    r"|\s*(?:коэф\w*\.?|индекс\w*)\s+к\s+(?:позиции|расценке)"
    r"|\s*(?:пз|озп|от|эм|мат)\s*=\s*\d",
    re.IGNORECASE,
)

# Расценка на работу; буква после названия сборника: монтаж, наладка, ремонт.
_NORM_RE = re.compile(r"(?:гэсн|фер|тер|оер)(?P<part>мр|м|п|р)?(?![а-я])")
# Перевозка и погрузка: у них свои сборники.
_TRANSPORT_RE = re.compile(r"(?:ф|т)?ссцпг|[тt]\d{2}-\d{2}")
_PRICE_RE = re.compile(r"фсбц|(?:ф|т)?ссц|тсц|тц(?![а-я])|цена|прайс|кп(?![а-я])|счет|коммерческ|каталог")
_MACHINE_RE = re.compile(r"фсэм|тсэм|91\.\d{2}")
_RESOURCE_RE = re.compile(r"\d{2}\.\d{1,2}\.\d{2}\.\d{2}|999-\d+")
#: Работы, которые дополняют предыдущую расценку: «Добавлять на каждые 5 мм».
_ADDITION_RE = re.compile(r"(?<![а-я])(?:добавлять|исключать)(?![а-я])")

#: При разборке материалы не расходуются: поправка к расценке обнуляет их.
_NO_MATERIALS_RE = re.compile(r"демонтаж|(?<![а-я])м(?:р|ат)\s*=\s*0(?![.,]?\d)")

_MACHINE_HOURS = "маш.-ч"


class CodeKind(str, Enum):
    """Что стоит в позиции сметы по её шифру."""

    WORK = "work"
    TEST = "test"
    SUPPLY = "supply"
    MACHINE = "machine"


def code_kind(code: str) -> CodeKind | None:
    """Вид позиции по шифру обоснования; ``None`` — шифр незнаком."""
    text = re.sub(r"\s+", "", norm_text(code))
    if match := _NORM_RE.match(text):
        return CodeKind.TEST if match["part"] == "п" else CodeKind.WORK
    if _TRANSPORT_RE.match(text):
        return CodeKind.WORK
    if _MACHINE_RE.match(text):
        return CodeKind.MACHINE
    if _PRICE_RE.match(text) or _RESOURCE_RE.match(text):
        return CodeKind.SUPPLY
    return None


def clean_name(text: str) -> str:
    """Название расценки без поправок и расчёта объёма, одной строкой."""
    match = _TAIL_RE.search(text)
    return " ".join((text[: match.start()] if match else text).split()).strip(" ;,")


def _number(text: str) -> float | None:
    """Число из ячейки количества; расчёт под ним («21/100») не читается."""
    lines = text.strip().split("\n")
    if _SMALL_RE.fullmatch(text.strip()):  # так Excel отдаёт совсем малые числа
        return round(float(text.replace(",", ".")), 8)
    # Узкая графа переносит длинное число по цифрам, расчёт же содержит знаки действий.
    whole = "".join(lines)
    match = _QUANTITY_RE.fullmatch(whole.strip()) or _QUANTITY_RE.fullmatch(lines[0].strip())
    if match is None:
        return None
    value = re.sub(r"\s", "", match.group()).replace(",", ".")
    return round(float(re.sub(r"^[–−]", "-", value)), 8)


@dataclass(slots=True)
class Row:
    """Строка документа: таблицы или текста между таблицами.

    Attributes:
        cells: Ячейки слева направо, переводы строк сохранены.
        sheet: Лист Excel.
        page: Страница PDF.
        table: Номер таблицы.
        row: Номер строки.
        first: Первая строка таблицы на странице: сюда попадает перенесённый остаток названия.
    """

    cells: list[str]
    sheet: str | None = None
    page: int | None = None
    table: int | None = None
    row: int | None = None
    first: bool = False
    #: Итог объединён с предыдущей строкой Word. Подставлять число слева нельзя.
    merged_qty: bool = False
    #: Строка Word короче сетки без указания места пропуска.
    short_grid: bool = False


@dataclass(slots=True)
class _Columns:
    code: int
    name: int
    unit: int | None
    qty: int
    #: Графа правее количества: дальше идут цены.
    end: int
    #: Число граф: у таблицы другой ширины шапка своя.
    width: int
    #: Графа названа просто «Наименование»: сметой таблицу делают шифры расценок в строках.
    loose: bool = False
    #: В такой таблице уже встретился шифр расценки.
    proven: bool = False


@dataclass(slots=True)
class _Item:
    """Позиция сметы вместе с тем, что о ней сказано в строках под ней."""

    row: Row
    code: str
    name: str
    unit: str
    quantity: float | None
    section: str
    title: str
    #: Количество так, как оно написано.
    amount: str = ""
    #: Под позицией уже стоят её затраты: название закончилось.
    closed: bool = False


@dataclass(slots=True)
class _Machine:
    row: Row
    name: str
    hours: float | None
    extra_sources: list[SourceRef] = field(default_factory=list)


def _is_priced(code: str) -> bool:
    return code_kind(code) in (CodeKind.WORK, CodeKind.TEST)


def _header_columns(cells: list[str]) -> _Columns | None:
    """Графы локальной сметы: шифр, название работ, единица и количество."""
    texts = [norm_text(cell) for cell in cells]

    def find(test: Any) -> int | None:
        return next((index for index, text in enumerate(texts) if text and test(text)), None)

    name = find(lambda text: re.search(r"наименование\s+(?:[а-я]+\s+и\s+)?работ", text) is not None)
    loose = name is None
    if loose:
        name = find(lambda text: text.startswith("наименование"))
    code = find(lambda text: "обоснован" in text or "шифр" in text or "расценк" in text or "норматив" in text)
    qty = find(lambda text: text.startswith(("кол", "объем")))
    if name is None or code is None or qty is None or len({name, code, qty}) < 3:
        return None
    unit = find(lambda text: text.startswith("ед"))
    after = [index for index, text in enumerate(texts) if text and index > qty]
    return _Columns(code, name, unit, qty, after[0] if after else len(cells), len(cells), loose)


@dataclass(slots=True)
class EstimateReader:
    """Читает строки локальных смет одного документа по порядку."""

    path: str
    result: ExtractResult = field(default_factory=ExtractResult)
    _columns: _Columns | None = None
    _header_left: int = 0
    _title: str = ""
    _title_row: Row | None = None
    _wants_name: bool = False
    _section: str = ""
    _part: str = ""
    _found: int = 0
    _item: _Item | None = None
    _main: str = ""
    _machines: dict[str, _Machine] = field(default_factory=dict)
    #: Строки таблицы с шапкой «Наименование», в которой шифров расценок пока не было.
    _doubts: list[LeftRow] = field(default_factory=list)

    def read(self, rows: Iterable[Row]) -> None:
        """Прочитать строки одного листа, страницы или таблицы."""
        for row in rows:
            self._read(row)

    def restart(self) -> None:
        """Начать новый лист: графы прежнего на нём не действуют."""
        self._close()
        self._end_estimate()
        self._set_columns(None)
        self._title, self._title_row = "", None
        self._section = self._part = ""
        self._found = 0

    def finish(self) -> ExtractResult:
        """Дописать последнюю позицию и машины, вернуть результат документа."""
        self.restart()
        for machine in self._machines.values():
            count = 1 + len(machine.extra_sources)
            works = f"по смете, сумма по расценкам: {count}" if count > 1 else "по смете"
            if machine.hours is None:
                works = f"по смете, итог неизвестен, проверьте строки ({count})"
                self.result.warnings.append(f"{machine.name} — {works}")
            self.result.machines.append(
                MachineItem(
                    name=machine.name,
                    quantity=round(machine.hours, 4) if machine.hours is not None else None,
                    unit=_MACHINE_HOURS,
                    purpose=works,
                    file=self.path,
                    sheet=machine.row.sheet,
                    page=machine.row.page,
                    table=machine.row.table,
                    row=machine.row.row,
                    snippet=self._snippet(machine.row),
                    extra_sources=machine.extra_sources if machine.hours is None else [],
                )
            )
        self._machines.clear()
        result = self.result
        if not (result.works or result.machines or result.positions or result.leftovers.rows or result.leftovers.sheets):
            result.leftovers.sheets.append(LeftSheet(file=self.path, reason=_UNREAD_FILE))
        return result

    def _set_columns(self, columns: _Columns | None) -> None:
        """Начать или закончить таблицу; сомнительные строки чужой таблицы забываются."""
        self._columns, self._doubts = columns, []

    # --- строки -----------------------------------------------------------------

    def _read(self, row: Row) -> None:
        filled = [cell for cell in row.cells if cell.strip()]
        if not filled:
            return
        if len(set(filled)) == 1:
            self._line(row, " ".join(filled[0].split()))
            return
        header = _header_columns(row.cells)
        if header is not None:
            self._close()
            old = self._columns
            if old is not None and old.loose and header.loose and old.width == header.width:
                header.proven = old.proven  # шапка повторена на новой странице
                self._columns = header
            else:
                self._set_columns(header)
            self._header_left, self._wants_name = _HEADER_ROWS, False
            return
        if self._columns is None:
            self._miss(row)
            return
        if len(row.cells) != self._columns.width:
            # Началась другая таблица: сводный расчёт, коммерческое предложение.
            self._close()
            self._set_columns(None)
            self._miss(row)
            return
        if all(re.fullmatch(r"\d{1,2}", cell.strip()) for cell in filled):
            self._header_left = 0
            return
        if self._header_left:
            self._header_left -= 1
            if self._sub_header(row.cells):
                return
        self._table_row(row, self._columns)

    def _line(self, row: Row, text: str) -> None:
        """Одинокая строка: заголовок сметы, раздел или подзаголовок."""
        if self._columns is not None and self._continues(row, self._columns):
            return
        if _TITLE_RE.match(text):
            self._close()
            self._end_estimate()
            self._title, self._title_row, self._wants_name = "", row, True
            self._section = self._part = ""
            self._found = 0
        elif _SECTION_RE.match(text):
            self._close()
            self._section, self._part = text, ""
        elif _SERVICE_RE.match(text) or not any(char.isalpha() for char in text):
            return
        elif self._wants_name:
            self._title, self._wants_name = text, False
        elif self._columns is not None and not self._header_left and len(text) > 2:
            self._close()
            self._part = text

    def _sub_header(self, cells: list[str]) -> bool:
        """Вторая строка шапки: под «Количество» стоят «на единицу» и «всего»."""
        columns = self._columns
        assert columns is not None
        if self._cell(cells, 0) and _NUMBER_RE.fullmatch(self._cell(cells, 0)):
            return False
        texts = {i: norm_text(self._cell(cells, i)) for i in range(columns.qty, min(columns.end, len(cells)))}
        total = [i for i, text in texts.items() if "всего" in text]
        if total:
            columns.qty = total[-1]
        amounts = any(any(char.isdigit() for char in text) for text in texts.values())
        return bool(total) or not (self._cell(cells, columns.code) or amounts)

    def _table_row(self, row: Row, columns: _Columns) -> None:
        cells = row.cells
        raw_name = self._cell(cells, columns.name)
        code = " ".join(self._cell(cells, columns.code).split())
        unit = " ".join(self._cell(cells, columns.unit).split())
        number = " ".join(self._cell(cells, 0).split()) if columns.code else ""
        if row.merged_qty:
            quantity, amount = None, ""
            self.result.warnings.append(
                f"DOCX, таблица {row.table}, строка {row.row} — количество объединено по вертикали. "
                "Проверьте общий итог, отдельное количество не определено"
            )
        else:
            quantity = self._quantity(cells, columns)
            amount = " ".join(self._amount(cells, columns).split())

        # Расценка остаётся позицией, даже если в ней забыли номер или количество.
        kind = code_kind(code)
        priced = _is_priced(code)
        numbered = _NUMBER_RE.fullmatch(number) is not None
        known = (
            quantity is not None and (numbered or bool(unit) and priced)
            or priced and (numbered or bool(amount) or row.merged_qty or row.short_grid)
            or numbered and kind is CodeKind.MACHINE
        )
        if columns.loose and not columns.proven:
            if not priced:
                self._doubt(row, number, code, raw_name, unit, amount)
                return
            columns.proven = True
            self.result.leftovers.rows.extend(self._doubts)
            self._doubts = []
        # Для распознавания работы используем исходную строку, но при
        # неразмеченном пропуске число в графе количества может быть ценой.
        if row.short_grid:
            quantity = None
        if kind is CodeKind.MACHINE and quantity is None:
            # Шифр машины встречается и в служебных строках сметы.
            name = clean_name(raw_name)
            if (
                not any(char.isalpha() for char in name)
                or _COST_UNIT_RE.match(unit)
                or _SERVICE_RE.match(name)
                or _COST_RE.fullmatch(name)
            ):
                return
        if raw_name and (code or unit) and known:
            self._close()
            if unit != "%":  # доля от стоимости, а не позиция: вспомогательные материалы
                if row.short_grid:
                    amount = ""
                    if _number(unit) is not None:
                        unit = ""
                self._item = _Item(row, code, raw_name, unit, quantity, self._place(), self._title, amount)
            return
        if self._item is not None and not (unit or quantity is not None) and self._continues(row, columns):
            return
        if self._item is not None:
            self._item.closed = True
        if raw_name and unit and kind is CodeKind.MACHINE and (row.short_grid or not amount):
            # Пустые часы ресурса без номера тоже делают итог неизвестным.
            # Неразобранный текст количества остаётся в «Не разобрано».
            self._add_machine(row, clean_name(raw_name), None)
        elif raw_name and unit and quantity is not None and kind in (CodeKind.MACHINE, CodeKind.SUPPLY):
            self._resource(row, code, clean_name(raw_name), unit, quantity, kind)
        elif (left := self._lost(row, number, code, raw_name, unit, amount)) is not None:
            self.result.leftovers.rows.append(left)
            if numbered:
                self._close()

    def _continues(self, row: Row, columns: _Columns) -> bool:
        """Дописать остаток названия, перенесённый на следующую страницу."""
        item = self._item
        rest = self._cell(row.cells, columns.name)
        if item is None or item.closed or not row.first or item.row.page == row.page or not rest:
            return False
        if _SERVICE_RE.match(rest) or _SECTION_RE.match(rest) or _COST_RE.fullmatch(rest):
            return False
        code = self._cell(row.cells, columns.code)
        if len(code) == 1 and _is_priced(item.code) and _FULL_CODE_RE.search(item.code):
            return False  # номер затраты под расценкой: «1 | ОТ»
        item.name = f"{item.name}\n{rest}"
        item.code = f"{item.code}{code}"
        return True

    def _resource(
        self, row: Row, code: str, name: str, unit: str, quantity: float, kind: CodeKind
    ) -> None:
        """Строка под расценкой: машина или материал с шифром ресурса."""
        if kind is CodeKind.MACHINE:
            self._add_machine(row, name, quantity)
        else:
            work = clean_name(self._item.name) if self._item is not None else ""
            self._add_supply(row, code, name, unit, quantity, f"материал расценки: {work}" if work else "")

    # --- непрочитанное ----------------------------------------------------------

    def _lost(self, row: Row, number: str, code: str, name: str, unit: str, amount: str) -> LeftRow | None:
        """Строка с количеством, которую нельзя ни взять, ни молча пропустить."""
        kind = code_kind(code)
        if not (number or unit or kind is not None) or not (amount or number and kind is not None):
            return None
        if not any(char.isalpha() for char in name) or _COST_UNIT_RE.match(unit):
            return None
        if _COST_RE.fullmatch(name) or _SERVICE_RE.match(name):
            return None
        reason = _NO_CODE if kind is None else _NO_AMOUNT
        left = left_row(
            [" ".join(cell.split()) for cell in (number, code, clean_name(name), unit, amount)],
            reason,
            self._place(),
            file=self.path,
            sheet=row.sheet,
            page=row.page,
            table=row.table,
            row=row.row,
        )
        left.table_read = True
        return left

    def _doubt(self, row: Row, number: str, code: str, name: str, unit: str, amount: str) -> None:
        if (left := self._lost(row, number, code, name, unit, amount)) is not None:
            self._doubts.append(left)

    def _miss(self, row: Row) -> None:
        """Отметить лист, где расценки есть, а графы таблицы непонятны."""
        if not any(_is_priced(cell) and _PRICED_CELL_RE.search(cell) for cell in row.cells):
            return
        sheet = LeftSheet(file=self.path, page=row.page, sheet=row.sheet, reason=_UNREAD_TABLE)
        if sheet not in self.result.leftovers.sheets:
            self.result.leftovers.sheets.append(sheet)

    # --- запись -----------------------------------------------------------------

    def _close(self) -> None:
        """Записать позицию, строки которой закончились."""
        item, self._item = self._item, None
        if item is None:
            return
        self._found += 1
        name = clean_name(join_lines(item.name.split("\n")))
        unit = item.unit if item.row.short_grid else item.unit or self._unit_of_name(item.name)
        if not name:
            return
        kind = code_kind(item.code)
        if kind is CodeKind.MACHINE:
            self._add_machine(item.row, name, item.quantity)
            return
        if kind is None:
            by_name = name_kind(name) is not None or is_priced_work(name)
            kind = CodeKind.WORK if by_name else CodeKind.SUPPLY
        if kind is CodeKind.SUPPLY:
            self._add_supply(item.row, item.code, name, unit, item.quantity, item.section)
            return

        note = [f"расценка {item.code}"] if item.code else []
        if item.row.short_grid:
            note.append("возможно смещение граф, проверьте единицу и количество по исходной строке")
        if item.quantity is None and item.amount:
            note.append(f"количество в смете: {item.amount}")
        if _ADDITION_RE.search(norm_text(name)):
            note.append(f"дополняет работу: {self._main}" if self._main else "дополняет другую расценку")
        else:
            self._main = name
        self.result.works.append(
            WorkItem(
                name=name,
                unit=job_unit(unit),
                quantity=item.quantity,
                file=self.path,
                sheet=item.row.sheet,
                section=item.section or None,
                row=item.row.row,
                page=item.row.page,
                table=item.row.table,
                kind=self._job_kind(item, kind).value,
                snippet=self._snippet(item.row),
                code=item.code or "без шифра",
                note="; ".join(note) or None,
            )
        )

    def _job_kind(self, item: _Item, kind: CodeKind) -> JobKind:
        """Вид работы: наладку называет шифр, демонтаж — раздел, поправка к расценке или название."""
        if kind is CodeKind.TEST:
            return JobKind.TEST
        tail = norm_text(item.name)[len(norm_text(clean_name(item.name))) :]
        if _NO_MATERIALS_RE.search(tail) or JobKind.DEMOUNT in (title_kind(item.section), title_kind(item.title)):
            return JobKind.DEMOUNT
        return name_kind(clean_name(item.name)) or JobKind.BUILD

    def _add_machine(self, row: Row, name: str, hours: float | None) -> None:
        """Для полного итога нужны часы каждой строки, в том числе явные нули."""
        name = " ".join(name.split())
        key = norm_text(name)
        if key not in self._machines:
            self._machines[key] = _Machine(row, name, hours)
            return
        machine = self._machines[key]
        machine.extra_sources.append(
            SourceRef(
                file=self.path, sheet=row.sheet, page=row.page, table=row.table,
                row=row.row, snippet=self._snippet(row),
            )
        )
        if hours is None:
            machine.hours = None
        elif machine.hours is not None:
            machine.hours += hours

    def _add_supply(
        self, row: Row, code: str, name: str, unit: str, quantity: float | None, note: str
    ) -> None:
        self.result.positions.append(
            Position(
                name=name,
                unit=job_unit(unit),
                quantity=quantity,
                section=self._place() or None,
                note="; ".join(part for part in (f"шифр {code}" if code else "", note) if part) or None,
                flags=[ESTIMATE_SUPPLY],
                sources=[
                    SourceRef(
                        file=self.path,
                        sheet=row.sheet,
                        page=row.page,
                        table=row.table,
                        row=row.row,
                        snippet=self._snippet(row),
                    )
                ],
            )
        )

    def _end_estimate(self) -> None:
        """Отметить смету, из которой не прочиталось ни одной позиции."""
        if self._title_row is not None and not self._found:
            row = self._title_row
            self.result.leftovers.sheets.append(
                LeftSheet(file=self.path, page=row.page, sheet=row.sheet, reason=_UNREAD)
            )

    # --- мелочи -----------------------------------------------------------------

    @staticmethod
    def _cell(cells: list[str], index: int | None) -> str:
        return cells[index].strip() if index is not None and index < len(cells) else ""

    def _quantity(self, cells: list[str], columns: _Columns) -> float | None:
        """Количество; если графа «всего» пуста, оно стоит левее, «на единицу»."""
        first = columns.qty
        value = _number(self._cell(cells, first))
        if value is None and columns.unit is not None and self._cell(cells, 0):
            for index in range(first - 1, columns.unit, -1):
                if (value := _number(self._cell(cells, index))) is not None:
                    break
        return value

    def _amount(self, cells: list[str], columns: _Columns) -> str:
        """Количество так, как оно написано: «по факту», «2,5 (расчёт)»."""
        first = columns.unit + 1 if columns.unit is not None and columns.unit < columns.qty else columns.qty
        return next((text for index in range(columns.qty, first - 1, -1) if (text := self._cell(cells, index))), "")

    def _place(self) -> str:
        return ". ".join(part.rstrip(" .") for part in (self._section or self._title, self._part) if part)

    @staticmethod
    def _unit_of_name(name: str) -> str:
        """Единица под названием: в старых формах сметы отдельной графы у неё нет."""
        lines = [line.strip(" ()") for line in name.split("\n")[1:]]
        return next((line for line in reversed(lines) if is_unit(line)), "")

    @staticmethod
    def _snippet(row: Row) -> str:
        return snippet(" | ".join(" ".join(cell.split()) for cell in row.cells if cell.strip()))


# --- документы ------------------------------------------------------------------


def _excel_rows(sheet: Any) -> Iterator[Row]:
    for number, values in enumerate(sheet.iter_rows(max_col=_MAX_COLUMNS, values_only=True), 1):
        cells = ["" if value is None else str(value) for value in values]
        if any(cell.strip() for cell in cells):
            yield Row(cells, sheet=sheet.title, row=number)


def _read_excel(path: Path, reader: EstimateReader) -> None:
    workbook = openpyxl.load_workbook(path, data_only=True, read_only=True)
    try:
        for sheet in workbook.worksheets:
            # Размер листа, записанный в файле, бывает неверным.
            sheet.reset_dimensions()
            if sheet.sheet_state != "visible":
                # На скрытых листах остаются сметы других объектов, взятые за образец.
                if any(_header_columns(row.cells) for row in _excel_rows(sheet)):
                    reader.result.leftovers.sheets.append(
                        LeftSheet(file=reader.path, sheet=sheet.title, reason=_HIDDEN)
                    )
                continue
            reader.read(_excel_rows(sheet))
            reader.restart()
    finally:
        workbook.close()


def _between(page: Any, top: float, bottom: float) -> list[Row]:
    """Строки текста между таблицами: заголовок сметы, разделы, подзаголовки."""
    if bottom - top <= _EDGE:
        return []
    text = page.within_bbox((page.bbox[0], top, page.bbox[2], bottom), strict=False).extract_text() or ""
    return [Row([fix_mojibake(line)], page=page.page_number) for line in text.split("\n") if line.strip()]


def _open_row(page: Any, table: Any) -> tuple[list[str], int, float] | None:
    """Последняя строка таблицы, которую разрыв страницы оставил без нижней линии.

    Returns:
        Ячейки строки, число закрытых строк над ней и её низ; ``None`` — все строки закрыты.
    """
    whole = [index for index, row in enumerate(table.rows) if all(row.cells)]
    if not whole:
        return None
    columns = [(cell[0], cell[2]) for cell in table.rows[whole[-1]].cells]
    top = max(cell[3] for cell in table.rows[whole[-1]].cells)
    left, right = columns[0][0], columns[-1][1]
    bottom = max(
        (
            edge["bottom"]
            for edge in page.edges
            if edge["orientation"] == "v"
            and left - _EDGE <= edge["x0"] <= right + _EDGE
            and edge["top"] <= top + _GAP
        ),
        default=top,
    )
    if bottom - top < _GAP:
        return None
    cells = [
        page.within_bbox((x0, top, x1, bottom), strict=False).extract_text() or "" for x0, x1 in columns
    ]
    return cells, whole[-1] + 1, bottom


def _pdf_rows(page: Any, first_table: int) -> Iterator[Row]:
    top = page.bbox[1]
    tables = sorted(page.find_tables(), key=lambda table: table.bbox[1])
    for number, table in enumerate(tables, first_table):
        if table.bbox[1] < top - _EDGE:  # таблица внутри уже прочитанной
            continue
        yield from _between(page, top, table.bbox[1])
        rows, top = table.extract(), table.bbox[3]
        if (tail := _open_row(page, table)) is not None:
            rows[tail[1] :] = [tail[0]]
            top = max(top, tail[2])
        for index, cells in enumerate(rows, 1):
            yield Row(
                [fix_mojibake(cell or "") for cell in cells],
                page=page.page_number,
                table=number,
                row=index,
                first=index == 1,
            )
    yield from _between(page, top, page.bbox[3])


def _read_pdf(path: Path, reader: EstimateReader) -> None:
    tables = 0
    with pdfplumber.open(path) as document:
        reader.result.stats["pages"] = len(document.pages)
        for page in document.pages:
            if not page.chars:
                if page.images:
                    reader.result.leftovers.sheets.append(
                        LeftSheet(file=reader.path, page=page.page_number, reason=_NO_TEXT)
                    )
                continue
            rows = list(_pdf_rows(page, tables + 1))
            tables = max([tables, *(row.table or 0 for row in rows)])
            reader.read(rows)
            page.close()
    reader.result.stats["tables"] = tables


def _read_word(path: Path, reader: EstimateReader) -> None:
    document = Document(str(path))
    number = 0
    for block in document.iter_inner_content():
        if not hasattr(block, "rows"):
            reader.read([Row([block.text])])
            continue
        number += 1
        for index, row in enumerate(grid_rows(block, number, reader.result.warnings), 1):
            if row.unplaced:
                reader.result.leftovers.rows.append(
                    left_row(row.unplaced, UNREAD_TABLE, file=reader.path, table=number, row=index)
                )
                continue
            columns = reader._columns
            cells = row.values({"name": columns.name, "qty": columns.qty}) if columns else row.cells
            merged_qty = columns is not None and columns.qty in row.continued
            reader.read([Row(cells, table=number, row=index, merged_qty=merged_qty, short_grid=row.short)])
    reader.result.stats["tables"] = number


def extract(doc: DocumentRecord, path: Path) -> ExtractResult:
    """Прочитать локальные сметы документа.

    Сводный расчёт, сметы на проектирование и коммерческие предложения пропускаются:
    позиций с шифром расценки в них нет.

    Returns:
        Работы и машины документа. Оборудование и материалы лежат в ``positions`` с пометкой
        ``estimate_supply``, непрочитанные сметы и страницы — в ``leftovers.sheets``.
    """
    reader = EstimateReader(doc.path)
    read = {".pdf": _read_pdf, ".docx": _read_word}.get(path.suffix.lower(), _read_excel)
    read(path, reader)
    return reader.finish()
