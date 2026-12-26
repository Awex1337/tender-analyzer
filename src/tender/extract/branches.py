"""Что во что входит: состав изделия и размеры под общим названием.

Состав берётся только там, где о нём говорит сам документ:

* номер строки: «4.1» входит в изделие с номером «4»;
* слова «в составе» или «в комплекте» в названии изделия, под которым идут строки без номера;
* раздел «Детали …», где названо, чьи это детали;
* подпись таблицы: «Комплектация шкафа …», «Основные компоненты …».

Номер сам по себе состава не доказывает: у «1 Оборудование» и «1.1 …» первая строка — раздел.
Поэтому изделием считается строка с количеством или со словами о составе. Без признака строка
остаётся отдельной.

Здесь только читается устройство таблицы. Перечень деревом собирает :mod:`tender.tree`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from tender.extract.numbering import Label, label_of
from tender.schema import Branch, Position
from tender.work_words import looks_verbal, name_kind, title_kind

__all__ = ["BranchReader", "Line", "set_branches"]

#: Слова о составе в названии изделия.
_CONTENTS_RE = re.compile(r"(?i)(?<!\w)в\s+(?:составе|комплекте)(?!\w)")

#: Изделия, у которых бывает состав. Основы слов: падеж может быть любым.
_PRODUCT = (
    r"(?:шкаф|щит|ячейк|терминал|панел|стойк|пульт|ящик|сборк|установк|издели|конструкци|узл|узел"
    r"|сетк|каркас|рам|опор|плит|балк|ферм|колонн|фундамент|лестниц|площадк|блок)\w*"
)

#: Обозначение изделия: «КО-1», «С1», «ШМ210».
_CODE = r"(?-i:[А-ЯЁA-Z]{1,5}[\s-]?\d[\w.-]*)"

#: Раздел с деталями: один или с указанием, чьи они. «Детали трубопроводов» — самостоятельные изделия.
_PARTS_RE = re.compile(rf"(?i)детали(?:\s+(?:для\s+)?(?:{_PRODUCT}|{_CODE})(?!\w).*)?")

#: Подпись таблицы с составом одного изделия.
_CONTENTS_TABLE_RE = re.compile(
    rf"(?i)(?<!\w)(?:(?:комплектаци\w*|компонент\w*|комплектующи\w*)\s+(?:{_PRODUCT}|{_CODE}|(?-i:[А-ЯЁA-Z]{{3,}}))"
    rf"|состав\s+{_PRODUCT})(?!\w)"
)

#: Номер таблицы в подписи: к названию изделия не относится.
_TABLE_NO_RE = re.compile(r"(?i)^.*?(?<!\w)(?:таблиц\w*|табл\.)\s*[\w.]*\d\s*[-–—.:]*\s*")

#: Разделы спецификации: они делят строки одной конструкции, а не называют её.
_SECTION_RE = re.compile(
    r"(?i)(?:сборочные\s+единицы|детали|материал\w*|(?:[а-яё-]+(?:ые|ие)\s+)?(?:изделия|элементы)"
    r"|оборудование|комплекты|документация|(?:кабельн\w+\s+)?продукция)(?!\w).*"
)

_EDGES = " ,;:-–—"


@dataclass(frozen=True, slots=True)
class Line:
    """Строка таблицы для поиска состава.

    Attributes:
        row: Номер строки, как в :class:`~tender.schema.SourceRef`.
        number: Ячейка с номером позиции.
        name: Название.
        counted: Есть ли в графе количества число.
        filled: Заполнены ли графы кроме номера и названия.
        heading: Это заголовок раздела, а не позиция.
        title: Номер строки с общим названием, если в самой строке только размеры.
        title_name: Это общее название.
    """

    row: int
    number: str
    name: str
    counted: bool
    filled: bool = True
    heading: bool = False
    title: int | None = None
    title_name: str = ""


@dataclass(frozen=True, slots=True)
class _Head:
    """Строка, в которую могут входить другие. ``product`` — изделие, а не раздел."""

    branch: Branch
    product: bool


def _clean(text: str) -> str:
    return " ".join(text.split()).strip(_EDGES)


def _is_work(name: str) -> bool:
    return name_kind(name) is not None or title_kind(name) is not None or looks_verbal(name)


def _follows(label: Label, last: Label) -> bool:
    """Идёт ли номер сразу за ``last``: после «1.4» это «1.5», «2» и «1.4.1»."""
    if label == (*last, 1):
        return True
    depth = len(label)
    return depth <= len(last) and label == (*last[: depth - 1], last[depth - 1] + 1)


def _table_product(caption: str) -> str:
    """Название изделия, если таблица целиком его состав; иначе пустая строка."""
    text = _TABLE_NO_RE.sub("", " ".join(caption.split()))
    return _clean(text) if _CONTENTS_TABLE_RE.search(text) else ""


@dataclass(slots=True)
class BranchReader:
    """Читает таблицы одного документа по порядку: состав может продолжаться на следующем листе."""

    _heads: dict[Label, _Head] = field(default_factory=dict)
    _last: Label | None = None
    _page: int | None = None
    #: Конструкция, о которой идут разделы ниже: «Опора ОП-1», под ней «Детали:».
    _chapter: str = ""
    _parts: Branch | None = None

    def table(
        self, lines: list[Line], table: int | None, caption: str = "", page: int | None = None
    ) -> dict[int, Branch]:
        """Строки таблицы, которые во что-то входят: номер строки и ветка.

        Args:
            lines: Строки сверху вниз.
            table: Номер таблицы в документе.
            caption: Подпись таблицы.
            page: Лист; у Word его нет, и таблицы там друг друга не продолжают.
        """
        if not self._continues(lines, page):
            self._heads, self._last, self._chapter, self._parts = {}, None, "", None
        self._page = page

        whole = _table_product(caption)
        everything = Branch(title=whole, table=table, row=0) if whole else None
        found: dict[int, Branch] = {}
        loose: _Head | None = None  # изделие «в составе:», под которым идут строки без номера
        above: Line | None = None
        for line in lines:
            label = label_of(line.number)
            if line.heading or not (line.counted or line.filled):
                loose = self._heading(line, label, table)
                above = None
                continue
            branch = self._by_number(line, label, above, table) if label else None
            if branch is None and label is None and loose is not None:
                branch = loose.branch
            branch = branch or self._parts or everything
            if branch is None and line.title is not None:
                branch = Branch(kind="sizes", title=_clean(line.title_name), table=table, row=line.title)
            if branch is not None:
                found[line.row] = branch
            if label is not None:
                loose = self._remember(line, label, table)
            above = line
        return found

    def _continues(self, lines: list[Line], page: int | None) -> bool:
        """Продолжает ли таблица прежнюю: следующий лист и следующий номер."""
        if page is None or self._page is None or self._last is None or not 0 <= page - self._page <= 1:
            return False
        first = next((label for line in lines if (label := label_of(line.number))), None)
        return first is not None and _follows(first, self._last)

    def _heading(self, line: Line, label: Label | None, table: int | None) -> _Head | None:
        """Учесть заголовок; вернуть изделие, если это «… в составе:»."""
        name = _clean(line.name)
        self._parts = None
        if _PARTS_RE.fullmatch(name):
            # У раздела «Детали» без уточнения чьи они, говорит только заголовок над ним.
            if self._chapter or " " in name:
                # «Детали опоры» под «Опора ОП-1 …» и так говорят, чьи они.
                known = not self._chapter or name.split()[-1].lower() in self._chapter.lower()
                title = name if known else f"{self._chapter}: {name[:1].lower()}{name[1:]}"
                self._parts = Branch(title=title, table=table, row=line.row)
        elif not _SECTION_RE.fullmatch(name):
            self._chapter = name
        return self._remember(line, label, table) if label is not None else None

    def _remember(self, line: Line, label: Label, table: int | None) -> _Head | None:
        """Запомнить строку с номером; вернуть её, если под ней могут идти строки без номера."""
        self._heads = {key: head for key, head in self._heads.items() if key < label}
        contents = _CONTENTS_RE.search(line.name) is not None
        name = _clean(line.name)
        product = (line.counted and not line.heading) or contents
        head = _Head(
            branch=Branch(title=name, table=table, row=line.row),
            product=product and not _is_work(name) and (contents or not _SECTION_RE.fullmatch(name)),
        )
        self._heads[label] = head
        self._last = label
        return head if contents and head.product else None

    def _by_number(
        self, line: Line, label: Label, above: Line | None, table: int | None
    ) -> Branch | None:
        """Изделие, в которое строка входит по номеру; самое внешнее, если их несколько."""
        if len(label) < 2:
            return None
        if self._last is None or self._last[0] != label[0]:
            # Номера «1» выше не было: изделием может быть строка без номера с массой прямо над «1.1».
            if label[-1] == 1 and above is not None and _is_unnumbered_product(above):
                self._heads = {
                    label[:-1]: _Head(Branch(title=_clean(above.name), table=table, row=above.row), True)
                }
            else:
                return None
        for depth in range(1, len(label)):
            head = self._heads.get(label[:depth])
            if head is not None and head.product:
                return head.branch
        return None


def _is_unnumbered_product(line: Line) -> bool:
    return not line.number.strip() and not line.counted and line.filled and bool(line.name) and not _is_work(line.name)


def set_branches(positions: list[Position], branches: dict[int, Branch]) -> None:
    """Проставить ветки позициям одной таблицы по номеру их строки."""
    for position in positions:
        row = position.sources[0].row if position.sources else None
        if row is not None and row in branches:
            position.branch = branches[row]
