"""«Не разобрано»: строки таблиц с количеством, которые программа видит, но не прочитала.

Любая такая строка должна оказаться в перечне, в «Не вошло» или здесь. Модуль сам ничего
не извлекает и на перечень не влияет: он сверяет строки листа с тем, что из них получилось.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from itertools import groupby
from typing import TYPE_CHECKING, Any

from tender.extract.base import LeftGap, LeftRow, LeftSheet, Leftovers, snippet
from tender.extract.numbering import Numbering, label_of
from tender.pdf.layout import layout_text
from tender.pdf.quantity_rows import is_amount, is_quantity_row, quantity_rows, uncovered
from tender.pdf.row_split import has_quantity
from tender.pdf.spec_pages import is_foreign_title
from tender.pdf.table import RawTable, compact

if TYPE_CHECKING:  # pragma: no cover - только для подсказок типов
    from tender.pdf.layout import PageLayout

__all__ = [
    "LOST_ROW",
    "NOT_SPEC",
    "OUTSIDE",
    "UNREAD_TABLE",
    "WITH_WORK",
    "SheetAccount",
    "TableUse",
    "distinct_cells",
    "left_row",
    "lost_in_table",
]

#: Почему строка осталась неразобранной.
LOST_ROW = "в строке не нашлось названия"
OUTSIDE = "таблица прочитана, а эта строка в неё не попала"
UNREAD_TABLE = "таблица не прочитана"
NOT_SPEC = "таблица не похожа на спецификацию"
WITH_WORK = "материал записан рядом с работой, в перечень он не взят"

#: Почему лист попал в список непрочитанных.
_NO_PAGE = "лист не прочитан"
_NO_TABLE = "есть шапка таблицы, но строк под ней не нашлось"

#: Подпись таблицы. Она начинается с большой буквы: так её видно среди текста и слов шапки.
_TITLE_RE = re.compile(
    r"(?:Таблица\s+\S+\s*[–—-]?\s*)?(?=[А-ЯЁ])(?:[А-ЯЁ][а-яё]+(?:ая|ий|ые)\s+)?"
    r"(?:[Вв]едомост|[Сс]пецификаци|[Пп]еречень|[Жж]урнал|[Ээ]кспликаци|[Тт]ехнико-экономическ|[Пп]отребност)"
    r"[а-яё]*"
)

#: Подпись стоит не дальше стольких строк текста над первой строкой: между ними шапка.
_TITLE_LINES = 16

#: Слова шапки «Наименование» и «Кол.» стоят на одной высоте с такой точностью (pt).
_HEADER_EPS = 30.0
_NAME_WORD_RE = re.compile(r"(?i)наименование")
_QTY_WORD_RE = re.compile(r"(?i)кол(?:ичество|-во|\.)?")

#: Слова, с которых начинается название работы, а не поставки.
_WORK_NAME_RE = re.compile(
    r"(?i)(?:де)?монтаж|прокладка|укладка|засыпка|разработка|заделка|присоединение|испытани|проверка|наладка"
    r"|пусконаладо|измерени|окраска|рытье|разборка|вывоз|погрузка|снятие|доставка"
)

#: Строка продолжается на следующем листе не дальше чем через столько страниц.
_NEXT_PAGES = 2

_TITLE_LIMIT = 160
_SEP = " | "


def distinct_cells(cells: list[str]) -> list[str]:
    """Ячейки без повторов подряд: объединённая ячейка Word приходит несколько раз."""
    return [" ".join(cell.split()) for cell, _ in groupby(cells)]


def _title(text: str) -> str:
    """Подпись таблицы без текста, который стоял перед ней."""
    text = " ".join(text.split())
    starts = [match.start() for match in _TITLE_RE.finditer(text)]
    return text[starts[-1] :][:_TITLE_LIMIT].strip() if starts else ""


def _has_header(layout: PageLayout) -> bool:
    """True, когда на листе стоят рядом слова шапки «Наименование» и «Кол.»."""
    names = [word for word in layout.words if _NAME_WORD_RE.fullmatch(word.text)]
    amounts = [word for word in layout.words if _QTY_WORD_RE.fullmatch(word.text)]
    return any(
        amount.x0 > name.x0 and abs(amount.top - name.top) <= _HEADER_EPS
        for name in names
        for amount in amounts
    )


def _name(cells: list[str]) -> str:
    """Первая ячейка, похожая на название."""
    return next((cell for cell in cells if re.search(r"[^\W\d_]{3}", cell)), "")


def left_row(cells: list[str], reason: str, title: str = "", **place: Any) -> LeftRow:
    """Неразобранная строка с пометкой, похожа ли она на поставку.

    Args:
        cells: Ячейки строки.
        reason: Почему строка не разобрана.
        title: Подпись таблицы.
        place: Поля места :class:`~tender.extract.base.LeftRow`.
    """
    return LeftRow(
        text=snippet(_SEP.join(cell for cell in cells if cell.strip())),
        reason=reason,
        table_title=title,
        table_read=reason in (LOST_ROW, OUTSIDE, WITH_WORK),
        supply=not (is_foreign_title(title) or _WORK_NAME_RE.match(_name(cells))),
        **place,
    )


def lost_in_table(cells: list[str], qty: int | None) -> bool:
    """True, когда в строке прочитанной таблицы есть количество и хоть какой-то текст.

    Args:
        cells: Ячейки строки.
        qty: Индекс графы количества.
    """
    if qty is None or not 0 <= qty < len(cells):
        return False
    # «50 / 0,05» при единице «шт. / кг» — тоже количество.
    if not (has_quantity(cells[qty]) or is_amount(cells[qty])):
        return False
    if len(set(distinct_cells(cells))) < 2:  # заголовок на всю ширину: «220 кВ»
        return False
    return any(re.search(r"[^\W\d_]{2}", cell) for index, cell in enumerate(cells) if index != qty)


@dataclass(slots=True)
class TableUse:
    """Таблица листа и то, что из неё прочитано.

    Attributes:
        table: Таблица листа.
        number: Номер таблицы в документе; ``None`` — таблицу пропустили целиком.
        used: Номера строк (с 1), которые стали позициями.
    """

    table: RawTable
    number: int | None = None
    used: set[int] = field(default_factory=set)


class SheetAccount:
    """Учёт строк одного документа PDF: листы передаются по порядку."""

    def __init__(self, path: str) -> None:
        self._path = path
        self._left = Leftovers()
        self._numbering = Numbering()
        self._header: list[str] = []
        self._header_page = 0
        self._title = ""
        self._title_page = 0
        # Номера строк, которые уже показаны как неразобранные: пропуском они не считаются.
        self._shown: set[tuple[int, tuple[int, ...]]] = set()
        self._unnumbered: list[int] = []

    def page(self, number: int, layout: PageLayout | None, tables: list[TableUse], ocr: bool) -> None:
        """Сверить один лист.

        Args:
            number: Номер листа.
            layout: Разметка листа; ``None``, если известен только текст.
            tables: Таблицы листа сверху вниз.
            ocr: Лист распознан со скана: номера на нём читаются с ошибками.
        """
        for item in tables:
            self._table(number, item, ocr)
        if layout is None:
            return
        texts = [" ".join(row) for item in tables for row in item.table.rows]
        found = quantity_rows(layout)
        read = any(item.number is not None for item in tables)
        rows = uncovered(found, texts)
        if rows:
            above = [word for word in layout.words if word.bottom <= rows[0].top]
            lines = layout_text(above).split("\n")[-_TITLE_LINES:]
            title = "" if read or ocr else self._title_of(number, " ".join(lines))
            for row in rows:
                cells = row.text.split(_SEP)
                self._show(cells, OUTSIDE if read else UNREAD_TABLE, title, number)
        elif not found and not tables and _has_header(layout):
            self._left.sheets.append(LeftSheet(file=self._path, page=number, reason=_NO_TABLE))

    def unread(self, pages: list[int]) -> None:
        """Отметить листы, которые не удалось прочитать."""
        self._left.sheets.extend(
            LeftSheet(file=self._path, page=number, reason=_NO_PAGE) for number in pages
        )

    def result(self) -> Leftovers:
        """Неразобранное документа. Номера показанных строк из пропусков убраны."""
        for gap in self._numbering.gaps:
            page, table = gap.place
            near = {label for shown, label in self._shown if page - _NEXT_PAGES <= shown <= page}
            missing = [text for text in gap.missing if label_of(text) not in near]
            # У показанной строки номер мог не прочитаться: она тоже объясняет пропуск.
            unnamed = sum(page - _NEXT_PAGES <= shown <= page for shown in self._unnumbered)
            if len(missing) > unnamed:
                self._left.gaps.append(
                    LeftGap(
                        missing=missing,
                        after=gap.after,
                        before=gap.before,
                        file=self._path,
                        page=page,
                        table=table,
                    )
                )
        self._numbering.gaps.clear()
        return self._left

    def _title_of(self, page: int, text: str) -> str:
        """Подпись таблицы; лист без подписи продолжает таблицу предыдущего листа."""
        title = _title(text)
        if not title and page - self._title_page <= 1:
            title = self._title
        self._title, self._title_page = title, page
        return title

    def _show(self, cells: list[str], reason: str, title: str, page: int, **place: Any) -> None:
        if (label := label_of(cells[0])) is not None:
            self._shown.add((page, label))
        else:
            self._unnumbered.append(page)
        self._left.rows.append(left_row(cells, reason, title, file=self._path, page=page, **place))

    def _table(self, page: int, item: TableUse, ocr: bool) -> None:
        table, roles = item.table, item.table.roles
        title = self._title_of(page, table.caption)
        for offset, row in enumerate(table.rows):
            if offset + 1 not in item.used and lost_in_table(row, roles.get("qty")):
                reason = LOST_ROW if item.number is not None else NOT_SPEC
                self._show(row, reason, title, page, table=item.number, row=offset + 1)

        pos = roles.get("pos")
        if pos is None or ocr or is_foreign_title(title):
            return
        header = [compact(cell) for cell in table.header]
        if header != self._header or page - self._header_page > _NEXT_PAGES:
            self._numbering.restart()
        self._header, self._header_page = header, page
        for row in table.rows:
            if any(cell.strip() for cell in row) and pos < len(row):
                self._numbering.row(row[pos], (page, item.number))
