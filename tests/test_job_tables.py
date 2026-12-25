"""Работы и машины из таблиц PDF (придуманные листы)."""

from __future__ import annotations

from pathlib import Path

from tender.extract.base import ExtractResult, LeftRow
from tender.extract.job_tables import JobTables, add_jobs, take_left_jobs
from tender.ingest.inventory import DocumentRecord
from tender.pdf.table import RawTable
from tender.schema import Position, SourceRef
from tender.work_words import JobKind

_HEADER = ["№ п/п", "Наименование", "Ед. изм.", "Кол-во"]


def _table(page: int, caption: str = "") -> RawTable:
    return RawTable(
        page=page, header=_HEADER, roles={"name": 1, "unit": 2, "qty": 3}, caption=caption, rows=[["1", "Рейка", "шт", "2"]]
    )


def _rows(*names: str) -> list[Position]:
    return [
        Position(name=name, unit="шт", quantity=2, sources=[SourceRef(file="a.pdf", page=1, table=1, row=number)])
        for number, name in enumerate(names, start=1)
    ]


def _result() -> ExtractResult:
    return ExtractResult()


def test_kind_continues_on_next_page() -> None:
    """Подпись стоит на первой странице, следующая страница с той же шапкой её продолжает."""
    tables = JobTables()
    assert tables.kind(_table(3, "Ведомость объёмов работ")) is JobKind.BUILD
    assert tables.kind(_table(4)) is JobKind.BUILD
    assert tables.kind(_table(6)) is None
    assert tables.kind(_table(7, "Спецификация")) is None


def test_materials_stay_out_of_works() -> None:
    """В ведомости, где строки названы работами, остальные строки — материалы под ними."""
    result = _result()
    used = add_jobs(result, _rows("Монтаж полки", "Дюбель", "Окраска стен"), JobKind.BUILD)
    assert [work.name for work in result.works] == ["Монтаж полки", "Окраска стен"]
    assert used == {1, 3}


def test_priced_list_is_all_works() -> None:
    """Ведомость по расценкам называет изделия, но работы в ней все строки."""
    result = _result()
    add_jobs(result, _rows("Ящик до 5 кг", "Рейка на готовое основание", "Провод в коробе"), JobKind.BUILD)
    assert len(result.works) == 3


def test_machines_table() -> None:
    """Строки таблицы машин становятся машинами."""
    result = _result()
    add_jobs(result, _rows("Кран", "Лебёдка"), JobKind.MACHINE)
    assert [machine.name for machine in result.machines] == ["Кран", "Лебёдка"]
    assert result.works == []


def test_untitled_table_gives_only_named_works() -> None:
    """Без подписи берутся только строки, названные работой."""
    result = _result()
    add_jobs(result, _rows("Полка", "Монтаж полки"), None)
    assert [work.name for work in result.works] == ["Монтаж полки"]


def test_left_rows_become_works() -> None:
    """Строка без шапки с единицей и количеством — работа, остальные остаются неразобранными."""
    result = _result()
    result.leftovers.rows = [
        LeftRow(text=text, reason="нет шапки", file="a.pdf", page=2, table_title="Ведомость объёмов работ")
        for text in ("4 | Рытьё канавы | м3 | 1,5", "5 | Окраска ограды | м2 | 12", "без чисел")
    ]
    take_left_jobs(result)
    assert [(work.name, work.unit, work.quantity) for work in result.works] == [
        ("Рытьё канавы", "м3", 1.5),
        ("Окраска ограды", "м2", 12.0),
    ]
    assert [row.text for row in result.leftovers.rows] == ["без чисел"]


def test_pdf_work_list(tmp_path: Path) -> None:
    """Ведомость работ и потребность в машинах из PDF не пропадают и в позиции не попадают."""
    from pdf_helpers import draw_table, make_pdf_cyr

    from tender.extract import pdf_spec

    def page(caption: str, rows: list[list[str]]):
        def draw(c, font) -> None:
            c.setFont(font, 11)
            c.drawString(60, 780, caption)
            draw_table(c, font, 60, 765, [40, 260, 70, 70], [_HEADER, *rows])

        return draw

    path = make_pdf_cyr(
        tmp_path / "a.pdf",
        [
            page("Пусконаладочные работы", [["1", "Измерение сопротивления", "точка", "5"], ["2", "Выключатель", "шт", "4"]]),
            page("Спецификация оборудования", [["1", "Полка навесная", "шт", "3"], ["2", "Рейка", "шт", "4"]]),
        ],
    )
    doc = DocumentRecord(path="a.pdf", size=1, sha256="0", ext=".pdf", pages=2, spec_pages=[1, 2])
    result = pdf_spec.extract(doc, path)
    assert [(work.name, work.quantity) for work in result.works] == [("Измерение сопротивления", 5), ("Выключатель", 4)]
    assert [position.name for position in result.positions] == ["Полка навесная", "Рейка"]
