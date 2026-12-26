"""Состав изделий: признаки в таблице, ветки перечня, вынос строки."""

from __future__ import annotations

from pathlib import Path

import pytest
from docx import Document

from tender.assemble.merge import Item, build_positions
from tender.edits import Edits, applied, set_row, take_apart, transfer_edits
from tender.extract.branches import BranchReader, Line
from tender.extract.docx_tables import extract
from tender.extract.pdf_spec import TableContext, table_positions
from tender.ingest.inventory import DocumentRecord
from tender.pdf.table import RawTable
from tender.schema import Branch, Position, SourceRef
from tender.tree import build_tree


def _lines(*rows: tuple[str, str, bool]) -> list[Line]:
    """Строки «номер, название, есть ли количество»; без количества и номера — заголовок."""
    return [
        Line(row=number, number=label, name=name, counted=counted, filled=counted)
        for number, (label, name, counted) in enumerate(rows, start=1)
    ]


def _heads(lines: list[Line], caption: str = "") -> dict[int, tuple[str, int]]:
    found = BranchReader().table(lines, 1, caption)
    return {row: (branch.title, branch.row) for row, branch in found.items()}


def test_numbered_parts_belong_to_product() -> None:
    assert _heads(_lines(
        ("1", "Шкаф управления", True),
        ("1.1", "Реле", True),
        ("1.1.1", "Колодка", True),
        ("2", "Насос", True),
    )) == {2: ("Шкаф управления", 1), 3: ("Шкаф управления", 1)}


@pytest.mark.parametrize("title", ["Оборудование", "Материалы", "Кабельная продукция", "Наружное освещение"])
def test_numbered_section_is_not_product(title: str) -> None:
    """«1 Оборудование» и «1.1 Насос» — раздел, а не изделие с составом."""
    assert _heads(_lines(("1", title, False), ("1.1", "Насос", True), ("1.2", "Кран", True))) == {}


def test_counted_work_is_not_product() -> None:
    assert _heads(_lines(("1", "Монтаж шкафа", True), ("1.1", "Реле", True))) == {}


def test_rows_under_contents_words() -> None:
    assert _heads(_lines(
        ("1", "Щит распределительный, в составе:", True),
        ("", "Автомат", True),
        ("", "Счётчик", True),
        ("2", "Насос", True),
        ("", "Кран", True),
    )) == {
        2: ("Щит распределительный, в составе", 1),
        3: ("Щит распределительный, в составе", 1),
    }


def test_parts_section_needs_owner() -> None:
    """Просто «Детали» ничего не говорят; «Детали» под названием конструкции — её состав."""
    rows = [("", "Детали:", False), ("1", "Уголок", True), ("2", "Болт", True)]
    assert _heads(_lines(*rows)) == {}
    assert _heads(_lines(("", "Опора ОП-1", False), *rows)) == {
        3: ("Опора ОП-1: детали", 2),
        4: ("Опора ОП-1: детали", 2),
    }
    assert _heads(_lines(("", "Детали трубопроводов", False), ("1", "Отвод", True))) == {}


def test_next_section_ends_parts() -> None:
    assert list(_heads(_lines(
        ("", "Детали рамы Р-1", False), ("1", "Уголок", True), ("", "Материалы", False), ("2", "Краска", True),
    ))) == [2]


def test_caption_names_product() -> None:
    rows = _lines(("1", "Реле", True), ("2", "Автомат", True))
    assert _heads(rows, "Таблица 3 – Комплектация шкафа управления") == {
        1: ("Комплектация шкафа управления", 0),
        2: ("Комплектация шкафа управления", 0),
    }
    assert _heads(rows, "Таблица 3 – Перечень оборудования") == {}


def test_parts_continue_on_next_page_only_by_number() -> None:
    reader = BranchReader()
    reader.table(_lines(("4", "Шкаф", True), ("4.1", "Реле", True)), 1, page=1)
    assert list(reader.table(_lines(("4.2", "Автомат", True), ("5", "Насос", True)), 2, page=2)) == [1]
    assert reader.table(_lines(("5.7", "Кран", True)), 3, page=3) == {}


_HEADER = ["Поз.", "Наименование", "Марка", "Ед. изм.", "Кол-во"]
_ROWS = [
    ["1", "Шкаф управления", "ШУ-1", "шт.", "1"],
    ["1.1", "Реле", "Р-1", "шт.", "4"],
    ["2", "Насос", "Н-1", "шт.", "2"],
    ["", "Труба стальная:", "", "", ""],
    ["3", "∅50", "", "м", "3"],
    ["4", "∅80", "", "м", "4"],
]


def test_word_table_gives_branches(tmp_path: Path) -> None:
    document = Document()
    table = document.add_table(rows=len(_ROWS) + 1, cols=len(_HEADER))
    for row, values in zip(table.rows, [_HEADER, *_ROWS]):
        for cell, value in zip(row.cells, values):
            cell.text = value
    path = tmp_path / "spec.docx"
    document.save(path)
    positions = extract(DocumentRecord(path="spec.docx", ext=".docx", size=0, sha256="0" * 64), path).positions
    nodes = build_tree(positions)
    assert [(node.head, node.title, node.children) for node in nodes] == [
        (0, "", [1]), (2, "", []), (None, "Труба стальная", [3, 4]),
    ]


def test_pdf_reader_reports_headings() -> None:
    """Заголовки таблицы PDF известны поиску состава."""
    table = RawTable(
        page=1, header=_HEADER, rows=[["", "Детали рамы", "", "", ""], *_ROWS[:1]],
        roles={"pos": 0, "name": 1, "mark": 2, "unit": 3, "qty": 4}, ruled=True, row_gaps=[0.0, 0.0],
    )
    assert table_positions(table, TableContext(doc_path="spec.pdf", page=1, table_no=1)).headings == {1}


def _row(name: str, row: int, branch: Branch | None = None, file: str = "a.docx", **kwargs: object) -> Position:
    return Position(
        name=name, quantity=1.0, unit="шт", branch=branch,
        sources=[SourceRef(file=file, table=1, row=row)], **kwargs,
    )


_KIT = Branch(title="Шкаф", table=1, row=1)


def test_every_row_is_in_tree_once() -> None:
    inner = Branch(title="Блок", table=1, row=3)
    rows = [_row("Реле", 2, _KIT), _row("Шкаф", 1), _row("Блок", 3, _KIT), _row("Плата", 4, inner), _row("Насос", 5)]
    nodes = build_tree(rows)
    assert [(node.head, node.children) for node in nodes] == [(1, [0, 2, 3]), (4, [])]
    assert sorted(index for node in nodes for index in node.rows) == list(range(5))


def test_branch_does_not_cross_files_and_sites() -> None:
    other_file = [_row("Шкаф", 1), _row("Реле", 2, _KIT, file="b.docx")]
    other_site = [_row("Шкаф", 1, site="ПС Полевая"), _row("Реле", 2, _KIT, site="ПС Овражная")]
    for rows in (other_file, other_site):
        assert [node.children for node in build_tree(rows)] == [[], []]


def test_single_row_under_title_and_circle_stay_apart() -> None:
    title = Branch(title="Детали рамы", table=1, row=9)
    circle = [_row("А", 1, Branch(title="Б", table=1, row=2)), _row("Б", 2, Branch(title="А", table=1, row=1))]
    assert [node.head for node in build_tree([_row("Уголок", 1, title)])] == [0]
    assert [node.rows for node in build_tree(circle)] == [[0], [1]]


def test_other_document_lists_part_separately() -> None:
    """Если в другом документе та же вещь стоит отдельной позицией, она не прячется."""
    part = _row("Реле", 2, _KIT)
    agreed = _row("Реле", 5, Branch(title="Шкаф", table=1, row=4), file="b.docx")
    assert [p.branch for p in build_positions(Item(members=[part, agreed], rows=[[part], [agreed]]))] == [_KIT]
    alone = _row("Реле", 5, file="b.docx")
    assert [p.branch for p in build_positions(Item(members=[part, alone], rows=[[part], [alone]]))] == [None]


def test_take_apart_and_back() -> None:
    rows = [_row("Шкаф", 1), _row("Реле", 2, _KIT)]
    edits = take_apart(Edits(base="x"), rows, [1])
    assert applied(rows[1], edits.rows[0]).branch is None
    assert take_apart(edits, rows, [1], apart=False).rows == []
    with pytest.raises(ValueError):
        take_apart(edits, rows, [7])


def test_rename_keeps_branch() -> None:
    row = _row("Реле", 2, _KIT)
    after = row.model_copy(update={"name": "Реле времени", "branch": None})
    edits = set_row(Edits(base="x"), 0, row, after=after)
    assert applied(row, edits.rows[0]).branch == _KIT


def test_apart_survives_new_assembly() -> None:
    """После новой сборки вынесенная строка остаётся вынесенной, даже если ветка сдвинулась."""
    row = _row("Реле", 2, _KIT)
    edits = take_apart(Edits(base="x"), [row], [0])
    fresh = [_row("Насос", 7), row.model_copy(update={"branch": Branch(title="Шкаф", table=1, row=8)})]
    result = transfer_edits(edits, fresh, "y")
    moved = result[0] if isinstance(result, tuple) else result
    assert [(item.index, item.apart) for item in moved.rows] == [(1, True)]
