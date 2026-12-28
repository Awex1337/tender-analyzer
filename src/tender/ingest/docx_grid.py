"""Обход физических ячеек Word без рекурсивного поиска ячейки над текущей."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field

from docx.oxml.exceptions import InvalidXmlError
from docx.oxml.ns import qn
from docx.oxml.table import CT_Row, CT_Tc
from docx.table import Table, _Cell


@dataclass
class GridRow:
    """Текст в начале каждой ячейки. Пропуски и продолжения хранятся отдельно."""

    cells: list[str]
    above: dict[int, str] = field(default_factory=dict)
    #: Все графы продолжений, включая противоречащие началу объединения.
    continued: set[int] = field(default_factory=set)
    spans: dict[int, int] = field(default_factory=dict)
    unplaced: list[str] = field(default_factory=list)
    short: bool = False

    def expanded(self) -> list[str]:
        """Для шапки и просмотра показать объединённую ячейку во всех её графах."""
        cells = self.cells.copy()
        for start, text in self.above.items():
            cells[start] = text
        for start, width in self.spans.items():
            cells[start : start + width] = [cells[start]] * width
        return cells

    def values(self, *groups: dict[str, int], header: list[str] | None = None) -> list[str]:
        """Одну физическую ячейку относим максимум к одной смысловой графе."""
        cells = self.cells.copy()
        if not any(text.strip() for text in cells):
            return cells
        for start, text in self.above.items():
            cells[start] = text

        roles = {i: role for group in groups for role, i in group.items()}
        inherited = set(self.above)
        for start, width in self.spans.items():
            targets = [i for i in roles if start <= i < start + width]
            if len(targets) != 1 or targets[0] == start:
                continue
            target = targets[0]
            # Кроме номера рядом с названием, перенос возможен только через
            # пустые графы. Даже нераспознанная подпись может означать цену.
            if roles[target] != "name" and (
                header is None or any(header[start:target]) or any(header[target + 1 : start + width])
            ):
                continue
            cells[target], cells[start] = cells[start], ""
            if start in self.above:
                inherited.add(target)

        for group in groups:
            name, qty = group.get("name"), group.get("qty")
            if qty is not None and qty in self.continued:
                cells[qty] = ""
            own_amount = qty is not None and qty < len(cells) and bool(cells[qty].strip())
            if name is not None and name in inherited and not own_amount:
                cells[name] = ""
        return cells


def _same_columns(widths: list[int], reference: list[int]) -> bool:
    """У каждой пары физических ячеек строки и шапки есть общая графа сетки."""
    if len(widths) != len(reference):
        return False
    start = ref_start = 0
    for width, ref_width in zip(widths, reference):
        end, ref_end = start + width, ref_start + ref_width
        if start >= ref_end or ref_start >= end:
            return False
        start, ref_start = end, ref_end
    return start == ref_start


def _physical_cells(tr: CT_Row) -> tuple[list[CT_Tc], bool]:
    """Ячейки по порядку и признак того, что все обёртки удалось разобрать.

    Внутри sdt читаем только сохранённое содержимое. В tc не спускаемся:
    у таблицы внутри ячейки своя сетка.
    """
    cells: list[CT_Tc] = []

    def visit(parent) -> bool:
        complete = True
        for child in parent:
            if child.tag == qn("w:tc"):
                cells.append(child)
            elif child.tag == qn("w:sdt"):
                before = len(cells)
                contents = child.findall(qn("w:sdtContent"))
                if len(contents) != 1 or any(
                    node.tag not in (qn("w:sdtPr"), qn("w:sdtEndPr"), qn("w:sdtContent"))
                    for node in child
                ):
                    complete = False
                for content in contents:
                    if not visit(content):
                        complete = False
                if len(cells) == before:
                    complete = False
            elif child.tag not in (qn("w:trPr"), qn("w:tblPrEx")) and (len(child) or child.text):
                # Неизвестная обёртка может скрывать графы. Пустые метки
                # диапазонов (например, закладки) места в сетке не занимают.
                complete = False
        return complete

    complete = visit(tr)
    return cells, complete


def grid_rows(
    table: Table, number: int, warnings: list[str], *, align: bool = False
) -> Iterator[GridRow]:
    """Связать vMerge только с явным началом той же ширины на тех же колонках.

    Связи определяются в исходной сетке до выравнивания по шапке. Собственный
    текст продолжения сохраняется для описи и проверки расхождений.
    """
    previous: dict[tuple[int, int], str] = {}
    reference: list[int] = []
    grid_size = len(table._tbl.xpath("./w:tblGrid/w:gridCol"))
    for index, row in enumerate(table.rows, 1):
        where = f"DOCX, таблица {number}, строка {index}"
        failed = f"не удалось прочитать: {where}"
        physical, complete = _physical_cells(row._tr)
        texts = []
        for place, tc in enumerate(physical, 1):
            try:
                texts.append(_Cell(tc, table).text)
            except (ValueError, InvalidXmlError, TypeError):
                warnings.append(f"{failed}, ячейка {place} — повреждён текст")
                texts.append("")

        if not complete:
            warnings.append(f"{failed} — неясно расположение ячеек внутри элемента строки")
            previous = {}
            yield GridRow([], unplaced=texts)
            continue

        try:
            before, after = row.grid_cols_before, row.grid_cols_after
            widths = [tc.grid_span for tc in physical]
            size = before + sum(widths) + after
            # Не разворачивать произвольный счётчик из повреждённого XML.
            if not widths or min(widths) < 1 or min(before, after) < 0 or size > 65536:
                raise ValueError
        except (ValueError, InvalidXmlError, TypeError):
            warnings.append(f"{failed} — повреждена сетка, колонки не определены")
            previous = {}
            yield GridRow([], unplaced=texts)
            continue

        # Прежнее выравнивание сдвинутых объединений допустимо только у
        # полных строк. При пропусках на краях решает реальный номер графы.
        if index == 1 and not before and not after:
            reference = widths
        layout = widths
        if align and not before and not after and _same_columns(widths, reference):
            layout = reference

        # Дополняем до ширины шапки только для сохранения сетки. Без явной
        # разметки пропуска неизвестно, какая именно ячейка отсутствует.
        if index == 1 or not grid_size:
            grid_size = max(grid_size, size)
        if size < grid_size:
            warnings.append(f"{where} — строка короче сетки ({size} из {grid_size}), возможно смещение граф")

        current = {}
        result = GridRow([""] * max(size, grid_size), short=size < grid_size)
        offset = column = before
        for tc, text, width, span in zip(physical, texts, widths, layout, strict=True):
            key = offset, width
            merge = tc.vMerge
            if merge not in (None, "restart", "continue"):
                warnings.append(f"{failed}, графа {offset + 1} — повреждено объединение")
            if merge == "restart":
                current[key] = text
            elif merge == "continue":
                result.continued.update(range(column, column + span))
                location = f"{where}, графа {offset + 1}"
                if key not in previous:
                    warnings.append(f"{location} — проверьте объединение, начало в тех же графах не найдено")
                else:
                    current[key] = previous[key]
                    if text.strip() and text.strip() != previous[key].strip():
                        warnings.append(
                            f"{location} — в начале объединения «{previous[key]}», в продолжении «{text}». "
                            "Проверьте расхождение. Число из продолжения не используется как количество"
                        )
                    else:
                        result.above[column] = previous[key]
                        text = ""
            result.cells[column] = text
            if span > 1:
                result.spans[column] = span
            offset += width
            column += span
        previous = current
        yield result
