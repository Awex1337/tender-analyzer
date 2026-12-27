"""Обход физических ячеек Word без рекурсивного поиска ячейки над текущей."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field

from docx.oxml.exceptions import InvalidXmlError
from docx.table import Table, _Cell


@dataclass
class GridRow:
    """Текст в начале каждой ячейки. Пропуски и продолжения хранятся отдельно."""

    cells: list[str]
    above: dict[int, str] = field(default_factory=dict)
    spans: dict[int, int] = field(default_factory=dict)
    unplaced: list[str] = field(default_factory=list)

    def expanded(self) -> list[str]:
        """Для шапки и просмотра показать объединённую ячейку во всех её графах."""
        cells = self.cells.copy()
        for start, text in self.above.items():
            cells[start] = text
        for start, width in self.spans.items():
            cells[start : start + width] = [cells[start]] * width
        return cells

    def values(self, *groups: dict[str, int]) -> list[str]:
        """Общее название относится к отдельным количествам, само количество не копируем."""
        cells = self.cells.copy()
        if not any(text.strip() for text in cells):
            return cells
        for start, text in self.above.items():
            cells[start] = text
        for roles in groups:
            name, qty = roles.get("name"), roles.get("qty")
            if qty is not None and qty in self.above:
                cells[qty] = ""
            if name is None:
                continue
            # Название может занимать и графы слева (например, номер).
            origin = name
            for start, width in self.spans.items():
                if start < name < start + width and not any(start <= i < name for i in roles.values()):
                    origin = start
                    cells[name], cells[start] = cells[start], ""
                    break
            if origin in self.above and (qty is None or qty >= len(cells) or not cells[qty].strip()):
                cells[name] = ""
        return cells


def grid_rows(
    table: Table, number: int, warnings: list[str], *, align: bool = False
) -> Iterator[GridRow]:
    """Связать vMerge только с явным началом той же ширины на тех же колонках.

    Связи определяются в исходной сетке до выравнивания по шапке. Текст самой
    ячейки имеет приоритет, даже если в разметке она объявлена продолжением.
    """
    previous: dict[tuple[int, int], str] = {}
    reference: list[int] = []
    for index, row in enumerate(table.rows, 1):
        where = f"не удалось прочитать: DOCX, таблица {number}, строка {index}"
        physical = row._tr.tc_lst
        texts = []
        for place, tc in enumerate(physical, 1):
            try:
                texts.append(_Cell(tc, table).text)
            except (ValueError, InvalidXmlError, TypeError):
                warnings.append(f"{where}, ячейка {place} — повреждён текст")
                texts.append("")

        try:
            before, after = row.grid_cols_before, row.grid_cols_after
            widths = [tc.grid_span for tc in physical]
            size = before + sum(widths) + after
            # Не разворачивать произвольный счётчик из повреждённого XML.
            if not widths or min(widths) < 1 or min(before, after) < 0 or size > 65536:
                raise ValueError
        except (ValueError, InvalidXmlError, TypeError):
            warnings.append(f"{where} — повреждена сетка, колонки не определены")
            previous = {}
            yield GridRow([], unplaced=texts)
            continue

        # Прежнее выравнивание сдвинутых объединений допустимо только у
        # полных строк. При пропусках на краях решает реальный номер графы.
        if index == 1 and not before and not after:
            reference = widths
        layout = widths
        if (align and not before and not after
                and len(widths) == len(reference) > 1 and sum(reference) == size):
            layout = reference

        current = {}
        result = GridRow([""] * size)
        offset = column = before
        for tc, text, width, span in zip(physical, texts, widths, layout, strict=True):
            key = offset, width
            merge = tc.vMerge
            if merge not in (None, "restart", "continue"):
                warnings.append(f"{where}, графа {offset + 1} — повреждено объединение")
            if merge == "restart":
                current[key] = text
            elif merge == "continue":
                if key in previous and (not text.strip() or text.strip() == previous[key].strip()):
                    result.above[column] = current[key] = previous[key]
                    text = ""
                elif not text.strip():
                    warnings.append(f"{where}, графа {offset + 1} — нет начала объединения в тех же графах")
            result.cells[column] = text
            if span > 1:
                result.spans[column] = span
            offset += width
            column += span
        previous = current
        yield result
