"""«Не разобрано»: что попадает в список из PDF, Word и Excel и как он показывается."""

from __future__ import annotations

import json
from pathlib import Path

import openpyxl
import pytest
from docx import Document
from pdf_helpers import draw_table, make_pdf_cyr
from reportlab.pdfgen import canvas

from tender.edits import AddedPosition, open_edits, save_edits
from tender.export.result_xlsx import SHEET_LEFT, export_result_xlsx
from tender.extract import docx_tables, pdf_spec, vor_xlsx
from tender.extract.base import LeftGap, LeftRow, LeftSheet, Leftovers
from tender.extract.left_rows import LOST_ROW, NOT_SPEC, OUTSIDE, UNREAD_TABLE, left_row, lost_in_table
from tender.ingest.inventory import DocumentRecord
from tender.leftovers import LEFTOVERS_NAME, load_leftovers, sort_leftovers, view_leftovers
from tender.schema import Position, PositionList, RejectedPosition, SourceRef

_HEADER = ["Поз.", "Наименование", "Ед. изм.", "Кол."]
_WIDTHS = [40.0, 250.0, 60.0, 50.0]


def _record(ext: str, **kwargs: object) -> DocumentRecord:
    return DocumentRecord(path=f"raw/doc{ext}", ext=ext, size=1, sha256="0" * 64, **kwargs)


def _pdf(path: Path, *pages: list[tuple[float, list[list[str]]]]) -> Path:
    """PDF, где на каждой странице стоят таблицы: верх и строки."""

    def draw(tables: list[tuple[float, list[list[str]]]]):
        def page(c: canvas.Canvas, font: str) -> None:
            for top, rows in tables:
                draw_table(c, font, 40, top, _WIDTHS, rows, row_height=18)

        return page

    return make_pdf_cyr(path, [draw(tables) for tables in pages])


def _extract_pdf(tmp_path: Path, *pages: list[tuple[float, list[list[str]]]], **kwargs: object):
    path = _pdf(tmp_path / "doc.pdf", *pages)
    return pdf_spec.extract(_record(".pdf", pages=len(pages), **kwargs), path)


def test_read_table_leaves_nothing(tmp_path: Path) -> None:
    """Все строки стали позициями: список пуст."""
    result = _extract_pdf(
        tmp_path, [(800, [_HEADER, ["1", "Полка навесная", "шт.", "4"], ["2", "Скоба малая", "шт.", "8"]])]
    )

    assert len(result.positions) == 2
    assert result.leftovers == Leftovers()


def test_table_without_header_is_shown(tmp_path: Path) -> None:
    """Таблица без шапки не читается, но её строки видны."""
    result = _extract_pdf(tmp_path, [(800, [["1", "Полка навесная", "шт.", "4"], ["2", "Скоба", "шт.", "8"]])])

    assert result.positions == []
    assert [(row.text, row.reason, row.page) for row in result.leftovers.rows] == [
        ("1 | Полка навесная | шт. | 4", UNREAD_TABLE, 1),
        ("2 | Скоба | шт. | 8", UNREAD_TABLE, 1),
    ]


def test_row_outside_read_table(tmp_path: Path) -> None:
    """Рядом с прочитанной таблицей стоит кусок без шапки."""
    result = _extract_pdf(
        tmp_path,
        [
            (800, [_HEADER, ["1", "Полка навесная", "шт.", "4"]]),
            (400, [["7", "Петля дверная", "шт.", "2"]]),
        ],
    )

    lost = [row for row in result.leftovers.rows if "Петля" in row.text]
    read = [position for position in result.positions if "Петля" in position.name]
    assert len(lost) + len(read) == 1
    assert all(row.reason == OUTSIDE for row in lost)


def test_gap_in_numbers(tmp_path: Path) -> None:
    """Нет строки 2: пропуск назван, перечень не меняется."""
    rows = [_HEADER, ["1", "Полка навесная", "шт.", "4"], ["3", "Скоба малая", "шт.", "8"]]
    result = _extract_pdf(tmp_path, [(800, rows)])

    assert len(result.positions) == 2
    assert [(gap.missing, gap.after, gap.before, gap.page) for gap in result.leftovers.gaps] == [
        (["2"], "1", "3", 1)
    ]


def test_skipped_page_is_accounted(tmp_path: Path) -> None:
    """Страница, которую опись не сочла спецификацией: позиций нет, строки видны."""
    spec = ["Поз.", "Наименование и техническая характеристика", "Ед. изм.", "Кол."]
    works = [_HEADER, ["1", "Полка навесная", "шт.", "4"]]
    result = _extract_pdf(
        tmp_path,
        [(800, [spec, ["1", "Скоба малая", "шт.", "8"]])],
        [(800, works)],
        spec_pages=[1],
        other_table_pages=[2],
    )

    assert [position.name for position in result.positions] == ["Скоба малая"]
    assert [(row.text, row.reason, row.page) for row in result.leftovers.rows] == [
        ("1 | Полка навесная | шт. | 4", NOT_SPEC, 2)
    ]


def test_double_quantity_on_skipped_page(tmp_path: Path) -> None:
    """Количество через дробь на пропущенной странице тоже видно."""
    spec = ["Поз.", "Наименование и техническая характеристика", "Ед. изм.", "Кол."]
    result = _extract_pdf(
        tmp_path,
        [(800, [spec, ["1", "Скоба малая", "шт.", "8"]])],
        [(800, [_HEADER, ["1", "Полка навесная", "шт. / кг", "50 / 0,05"]])],
        spec_pages=[1],
        other_table_pages=[2],
    )

    assert [row.text for row in result.leftovers.rows] == ["1 | Полка навесная | шт. / кг | 50 / 0,05"]


def test_pages_without_header_are_accounted(tmp_path: Path) -> None:
    """В документе, где разбирается только спецификация, строки видны на любом листе."""
    spec = ["Поз.", "Наименование и техническая характеристика", "Ед. изм.", "Кол."]
    result = _extract_pdf(
        tmp_path,
        [(800, [spec, ["1", "Скоба малая", "шт.", "8"]])],
        [(800, [["2", "Полка навесная", "шт.", "4"]])],
        [(800, [["3", "Петля дверная", "шт. / кг", "2 / 0,3"]])],
        [(800, [["Просто текст", "без", "всякого", "числа"]])],
        [(800, [["9", "Крюк настенный", "шт.", "5"]])],
        spec_pages=[1],
    )

    assert [position.name for position in result.positions] == ["Скоба малая"]
    assert [(row.text, row.reason, row.page) for row in result.leftovers.rows] == [
        ("2 | Полка навесная | шт. | 4", UNREAD_TABLE, 2),
        ("3 | Петля дверная | шт. / кг | 2 / 0,3", UNREAD_TABLE, 3),
        ("9 | Крюк настенный | шт. | 5", UNREAD_TABLE, 5),
    ]


def test_scan_without_ocr_is_unread_sheet(tmp_path: Path) -> None:
    """Скан без распознавания попадает в список непрочитанных листов."""
    result = _extract_pdf(tmp_path, [(800, [_HEADER])], scan_pages=[1])

    assert [sheet.page for sheet in result.leftovers.sheets] == [1]


def _docx(path: Path, rows: list[tuple[str, ...]]) -> Path:
    document = Document()
    table = document.add_table(rows=len(rows), cols=len(rows[0]))
    for row_no, row in enumerate(rows):
        for col_no, value in enumerate(row):
            table.cell(row_no, col_no).text = value
    document.save(path)
    return path


def test_docx_table_without_header(tmp_path: Path) -> None:
    path = _docx(tmp_path / "a.docx", [("Вид", "Мера", "Норма"), ("Полка навесная", "шт.", "4")])

    result = docx_tables.extract(_record(".docx"), path)

    assert result.positions == []
    assert [(row.text, row.reason) for row in result.leftovers.rows] == [
        ("Полка навесная | шт. | 4", UNREAD_TABLE)
    ]


def test_docx_read_rows_are_not_left(tmp_path: Path) -> None:
    rows = [("№", "Наименование", "Ед. изм.", "Кол-во"), ("1", "Полка навесная", "шт", "4")]
    result = docx_tables.extract(_record(".docx"), _docx(tmp_path / "a.docx", rows))

    assert len(result.positions) == 1
    assert result.leftovers.rows == []


def test_xlsx_sheet_without_header(tmp_path: Path) -> None:
    """Лист Excel без шапки ВОР: строки с количеством видны."""
    book = openpyxl.Workbook()
    book.active.title = "Лист"
    book.active.append(["Полка навесная", "шт", 4])
    book.active.append(["Просто текст", None, None])
    book.save(tmp_path / "a.xlsx")

    result = vor_xlsx.extract(_record(".xlsx"), tmp_path / "a.xlsx")

    assert [(row.text, row.sheet, row.row) for row in result.leftovers.rows] == [
        ("Полка навесная | шт | 4", "Лист", 1)
    ]


@pytest.mark.parametrize(
    ("cells", "lost"),
    [
        (["1", "", "Полка", "4"], True),
        (["1", "", "Полка", "50 / 0,05"], True),
        (["1", "", "Полка", "- / 19"], True),
        (["1", "", "Полка", "см. лист 3"], False),
        (["1", "", "", "4"], False),
        (["Раздел 2", "Раздел 2", "Раздел 2", "Раздел 2"], False),
        (["1", "", "Полка", ""], False),
    ],
)
def test_lost_in_table(cells: list[str], lost: bool) -> None:
    assert lost_in_table(cells, 3) is lost


@pytest.mark.parametrize(
    ("name", "title", "supply"),
    [
        ("Полка", "", True),
        ("Полка", "Ведомость материалов", True),
        ("Полка", "Ведомость демонтажа", False),
        ("Монтаж полок", "", False),
        ("Площадь участка", "Технико-экономические показатели", False),
    ],
)
def test_supply_mark(name: str, title: str, supply: bool) -> None:
    assert left_row([name, "шт.", "4"], LOST_ROW, title).supply is supply


def _row(text: str, page: int = 1, **kwargs: object) -> LeftRow:
    return LeftRow(text=text, reason=OUTSIDE, file="a.pdf", page=page, **kwargs)


def _position(name: str, quantity: float, mark: str | None = None) -> Position:
    source = SourceRef(file="b.pdf", page=1, row=1)
    return Position(name=name, mark=mark, quantity=quantity, unit="шт", sources=[source])


def test_sort_leftovers() -> None:
    """Прочитанное в другом месте и работы отделены от строк для проверки."""
    left = Leftovers(
        rows=[
            _row("1 | Полка навесная стальная | шт. | 4"),
            _row("2 | Полка навесная стальная | шт. | 5"),
            _row("3 | Разборка полок | шт. | 4", supply=False),
        ]
    )

    view = sort_leftovers(left, [_position("Полка навесная стальная", 4)])

    assert [item.row.text[:1] for item in view.known] == ["1"]
    assert [item.row.text[:1] for item in view.check] == ["2"]
    assert [item.row.text[:1] for item in view.other] == ["3"]


def test_broken_mark_is_recognised() -> None:
    """Марку, разорванную переносом, узнаём и без названия; другая марка не сходится."""
    known = [_position("Провод монтажный особо гибкий", 40, mark="ПГМ-LS-ТР 7х6")]

    view = sort_leftovers(Leftovers(rows=[_row("ПГМ LS- ТР 7х6 | м | 40"), _row("ПГМ LS- ТР 7х4 | м | 40")]), known)

    assert [item.row.text[:15] for item in view.known] == ["ПГМ LS- ТР 7х6 "]
    assert [item.row.text[:15] for item in view.check] == ["ПГМ LS- ТР 7х4 "]


def test_standard_is_not_a_part_of_name() -> None:
    """Стандарт в строке не мешает узнать короткое название."""
    rows = [_row("3 | Штифт | Ш8х20 | шт. / кг | 52 / 0,4 | ГОСТ Р ИСО 1234- 2000")]

    assert len(sort_leftovers(Leftovers(rows=rows), [_position("Штифт", 52, mark="Ш8х20")]).known) == 1


def test_same_row_from_two_places_is_one_item() -> None:
    """Повтор строки с другим номером складывается, места видны оба."""
    rows = [_row("1 | Полка | шт. | 4"), _row("8. | Полка | шт. | 4", page=5)]

    view = sort_leftovers(Leftovers(rows=rows), [])

    assert [item.places for item in view.check] == [["a.pdf, стр. 1", "a.pdf, стр. 5"]]


def test_unread_sheets() -> None:
    """Таблица работ листом для проверки не считается."""
    left = Leftovers(
        rows=[
            _row("Полка | шт. | 4", table_read=False),
            _row("Скоба | шт. | 4", table_read=False),
            _row("Разборка | шт. | 4", page=2, table_read=False, supply=False),
        ],
        sheets=[LeftSheet(file="c.pdf", page=3, reason="лист не прочитан")],
    )

    assert [(s.place, s.rows) for s in sort_leftovers(left, []).sheets] == [
        ("a.pdf, стр. 1", 2),
        ("c.pdf, стр. 3", 0),
    ]


def _work(folder: Path, left: Leftovers | None, rejected: list[Position] = []) -> Path:  # noqa: B006
    folder.mkdir(parents=True, exist_ok=True)
    result = PositionList(tender="t", origin="pipeline", positions=[_position("Стойка", 1)])
    (folder / "result.json").write_text(result.model_dump_json(), encoding="utf-8")
    payload = [RejectedPosition(position=p, reason="работа").model_dump(mode="json") for p in rejected]
    (folder / "rejected.json").write_text(json.dumps(payload), encoding="utf-8")
    if left is not None:
        (folder / LEFTOVERS_NAME).write_text(left.model_dump_json(), encoding="utf-8")
    return folder


def test_old_tender_has_no_view(tmp_path: Path) -> None:
    folder = _work(tmp_path, None)
    assert load_leftovers(folder) is None
    assert view_leftovers(folder) is None


def test_view_counts_rejected_and_added(tmp_path: Path) -> None:
    """Отброшенная строка разобрана, а вписанная пользователем больше не требует проверки."""
    left = Leftovers(rows=[_row("Полка навесная | шт. | 4"), _row("Скоба малая | шт. | 8")])
    folder = _work(tmp_path, left, rejected=[_position("Полка навесная", 4)])

    assert [item.row.text[:5] for item in view_leftovers(folder).check] == ["Скоба"]

    _, edits, _ = open_edits(folder)
    edits.added.append(AddedPosition.of(_position("Скоба малая", 8)))
    save_edits(folder / "edits.json", edits)

    assert view_leftovers(folder).check == []


def test_xlsx_sheet(tmp_path: Path) -> None:
    """Лист «Не разобрано»: сначала строки для проверки; текст не становится формулой."""
    left = Leftovers(
        rows=[_row("Работа | шт. | 1", supply=False), _row("=Полка | шт. | 4")],
        gaps=[LeftGap(missing=["5"], after="4", before="6", file="a.pdf", page=2, table=1)],
    )

    path = export_result_xlsx([], [], [], [], [], [], tmp_path / "r.xlsx", sort_leftovers(left, []))

    sheet = openpyxl.load_workbook(path)[SHEET_LEFT]
    rows = list(sheet.iter_rows(min_row=2, values_only=True))
    assert [row[0] for row in rows] == ["проверить", "пропуск в нумерации", "похоже, не поставка"]
    assert rows[0][1] == "'=Полка | шт. | 4"
    assert rows[1][1:] == ("нет № 5", None, "a.pdf, стр. 2, таблица 1")
