"""Общее название над строками с одними размерами: Word и PDF."""

from __future__ import annotations

from pathlib import Path

import pytest
from docx import Document

from tender.assemble.cleanup import clean_positions
from tender.assemble.works import split_jobs
from tender.extract.base import ExtractResult
from tender.extract.docx_tables import extract
from tender.extract.pdf_spec import TableContext, table_positions
from tender.extract.size_rows import size_titles
from tender.ingest.inventory import DocumentRecord
from tender.pdf.table import RawTable

_HEADER = ["Поз.", "Наименование", "Тип, марка", "Ед. изм.", "Кол-во", "Примечание"]
_ROLES = {"pos": 0, "name": 1, "mark": 2, "unit": 3, "qty": 4, "note": 5}

_PIPES = [
    ["", "Труба стальная:", "ГОСТ 1111-11", "", "", ""],
    ["1", "б=2 мм   ∅50", "08Х18", "м", "3", ""],
    ["2", "б=2 мм ∅80", "", "м", "4", "окрасить"],
    ["3", "Кран шаровой", "КШ-1", "шт.", "2", ""],
]


def _word(tmp_path: Path, rows: list[list[str]]) -> ExtractResult:
    document = Document()
    table = document.add_table(rows=len(rows) + 1, cols=len(_HEADER))
    for row, values in zip(table.rows, [_HEADER, *rows]):
        for cell, value in zip(row.cells, values):
            cell.text = value
    path = tmp_path / "spec.docx"
    document.save(path)
    return extract(DocumentRecord(path="spec.docx", ext=".docx", size=0, sha256="0" * 64), path)


def _pdf(rows: list[list[str]], ruled: bool = True):
    table = RawTable(
        page=1, header=_HEADER, rows=rows, roles=_ROLES, ruled=ruled, row_gaps=[0.0] * len(rows)
    )
    return table_positions(table, TableContext(doc_path="spec.pdf", page=1, table_no=1))


@pytest.fixture(params=["word", "pdf", "pdf_no_rules"])
def read(request: pytest.FixtureRequest, tmp_path: Path):
    """Позиции одних и тех же строк в каждом виде документа."""
    if request.param == "word":
        return lambda rows: _word(tmp_path, rows).positions
    return lambda rows: _pdf(rows, ruled=request.param == "pdf").positions


def test_title_goes_into_sizes(read) -> None:
    positions = read(_PIPES)
    assert [(p.name, p.quantity, p.unit) for p in positions] == [
        ("Труба стальная б=2 мм ∅50", 3, "м"),
        ("Труба стальная б=2 мм ∅80", 4, "м"),
        ("Кран шаровой", 2, "шт"),
    ]


def test_marks_are_kept(read) -> None:
    """Марка размера и ГОСТ названия стоят каждый в своей графе."""
    first, second, tap = read(_PIPES)
    assert (first.mark, first.gost) == ("08Х18", "ГОСТ 1111-11")
    assert (second.mark, second.gost, second.note) == (None, "ГОСТ 1111-11", "окрасить")
    assert (tap.mark, tap.gost) == ("КШ-1", None)


def test_title_mark_and_note_fill_only_empty_cells(read) -> None:
    _, first, second = read([
        ["1", "Болт", "", "шт.", "8", ""],
        ["", "Лоток перфорированный:", "ЛП", "", "", "цинк"],
        ["2", "100х50", "", "м", "3", ""],
        ["3", "200х50", "ЛП-У", "м", "4", "краска"],
    ])
    assert (first.mark, first.note) == ("ЛП", "цинк")
    assert second.mark == "ЛП-У"
    assert second.note == "краска; ЛП"


def test_title_without_colon(read) -> None:
    """Двоеточие могли не поставить: под названием всё равно одни размеры."""
    positions = read([["", "Труба стальная", "ГОСТ 1111-11", "", "", ""], *_PIPES[1:]])
    assert [(p.name, p.gost) for p in positions[:2]] == [
        ("Труба стальная б=2 мм ∅50", "ГОСТ 1111-11"),
        ("Труба стальная б=2 мм ∅80", "ГОСТ 1111-11"),
    ]


def test_title_does_not_become_group(read) -> None:
    """Название без ГОСТ раньше становилось группой и сбрасывало раздел."""
    first, second = read([
        ["", "Материалы", "", "", "", ""],
        ["", "Труба стальная:", "", "", "", ""],
        ["1", "∅50", "", "м", "3", ""],
        ["2", "Болт", "", "шт.", "8", ""],
    ])
    assert (first.name, first.group) == ("Труба стальная ∅50", "Материалы")
    assert (second.name, second.group) == ("Болт", "Материалы")


def test_numbered_title(read) -> None:
    [position] = read([
        ["1", "Труба стальная:", "ГОСТ 1111-11", "", "", ""],
        ["1.1", "Ду50", "", "м", "3", ""],
    ])
    assert position.name == "Труба стальная Ду50"


@pytest.mark.parametrize(
    "title", ["Насосная станция в составе:", "Вспомогательные материалы:", "Оборудование:", "В том числе:", "Крепёжные материалы", "Оборудование",
              "Детали:", "Закладные детали:", "Детали опоры ОП-1:", "Крепежные изделия:", "Материалы для монтажа:",
              "Комплект поставки:", "Примечание:", "Второй этаж:"]
)
def test_list_title_is_not_glued(read, title: str) -> None:
    names = [p.name for p in read([
        ["", title, "Завод", "", "", ""],
        ["1", "М8х40", "", "шт.", "3", ""],
        ["2", "Вентилятор", "", "шт.", "1", ""],
    ])]
    assert names[-2:] == ["М8х40", "Вентилятор"]


@pytest.mark.parametrize("title", ["Детали:", "Крепежные изделия:", "Материалы для монтажа:"])
def test_section_above_bare_size_stays_section(read, title: str) -> None:
    """Раздел с размером в первой строке не пропадает: строки под ним остаются в нём."""
    positions = read([
        ["", "Арматура", "", "", "", ""],
        ["1", "Кран шаровой", "", "шт.", "2", ""],
        ["", title, "", "", "", ""],
        ["2", "М8х40", "", "шт.", "3", ""],
        ["3", "Шайба", "", "шт.", "1", ""],
    ])
    assert [p.name for p in positions] == ["Кран шаровой", "М8х40", "Шайба"]
    assert [(p.group or "").rstrip(":") for p in positions] == ["Арматура", title[:-1], title[:-1]]


def test_full_names_under_title_are_not_glued(read) -> None:
    """Под строкой с двоеточием стоят обычные названия: всё читается как раньше."""
    names = [p.name for p in read([
        ["", "Щит навесной:", "Завод", "", "", ""],
        ["1", "Выключатель 16 А", "", "шт.", "3", ""],
        ["2", "∅50", "", "м", "1", ""],
    ])]
    assert names[-2:] == ["Выключатель 16 А", "∅50"]


def test_work_under_title_is_work(tmp_path: Path) -> None:
    result = _word(tmp_path, [
        ["", "Прокладка трубы:", "", "", "", ""],
        ["1", "∅50", "", "м", "3", ""],
    ])
    assert result.positions == []
    assert [(work.name, work.quantity) for work in result.works] == [("Прокладка трубы ∅50", 3)]


def test_several_sizes_in_one_word_row(tmp_path: Path) -> None:
    positions = _word(tmp_path, [
        ["", "Труба стальная:", "ГОСТ 1111-11", "", "", ""],
        ["1", "∅50\n∅80", "", "м", "3\n4", ""],
    ]).positions
    assert [(p.name, p.quantity, p.gost) for p in positions] == [
        ("Труба стальная ∅50", 3, "ГОСТ 1111-11"),
        ("Труба стальная ∅80", 4, "ГОСТ 1111-11"),
    ]


def test_source_row_stays_as_in_document(read) -> None:
    source = read(_PIPES)[0].sources[0]
    assert "∅50" in source.snippet and "Труба" not in source.snippet


@pytest.mark.parametrize(
    ("name", "glued"),
    [
        ("∅50", True),
        ("Ø50", True),
        ("70х40(h) / ∅35, L=90 мм", True),
        ("70/40", True),
        ("толщиной 2 мм", True),
        ("DN 50", True),
        ("М12х50", True),
        ("П1", False),
        ("ПВ 3х6", False),
        ("ТТ 10 кВ", False),
        ("Отвод ∅50", False),
        ("плиты 40 мм", False),
        ("1", False),
    ],
)
def test_what_counts_as_size(name: str, glued: bool) -> None:
    rows = [["", "Изделие стальное:", "", "", "", ""], ["1", name, "", "шт", "1", ""]]
    assert bool(size_titles(rows, _ROLES)) is glued


@pytest.mark.parametrize(
    "row",
    [
        ["", "Труба стальная ∅50", "", "", "", ""],
        ["", "Трубопроводы", "", "Трубопроводы", "Трубопроводы", ""],
        ["", "Монтаж трубопроводов", "", "", "", ""],
        ["", "Демонтажные работы", "", "", "", ""],
        ["", "Штробление стен", "", "", "", ""],
    ],
)
def test_not_a_title_without_colon(row: list[str]) -> None:
    """Название со своим размером, заголовок раздела и название работы размерам не передаются."""
    assert size_titles([row, ["1", "∅80", "", "м", "3", ""]], _ROLES) == {}


@pytest.mark.parametrize(
    ("title", "supply", "jobs"),
    [("Монтаж трубопроводов", ["∅50", "Кран шаровой"], []), ("Демонтаж трубопроводов", [], ["∅50", "Кран шаровой"])],
)
def test_work_title_keeps_its_rows(title: str, supply: list[str], jobs: list[str]) -> None:
    """Под монтажом стоят материалы, под демонтажом — демонтируемое, и размер, и полное название."""
    rows = [["", title, "", "", "", ""], ["1", "∅50", "", "м", "2", ""], ["2", "Кран шаровой", "", "шт", "1", ""]]
    split = split_jobs(*clean_positions(_pdf(rows).positions))
    assert [p.name for p in split.supply if p.quantity] == supply
    assert [p.name for p in split.jobs if p.quantity] == jobs


def test_title_with_quantity_is_position() -> None:
    rows = [["", "Труба стальная:", "", "м", "7", ""], ["1", "∅50", "", "м", "3", ""]]
    assert size_titles(rows, _ROLES) == {}


def test_empty_rows_do_not_break_the_list() -> None:
    rows = [_PIPES[0], [""] * 6, _PIPES[1], [""] * 6, _PIPES[2]]
    assert size_titles(rows, _ROLES) == {2: 0, 4: 0}
