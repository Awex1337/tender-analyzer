"""Пригодность вымышленных расчётов, от ячеек Excel до сохранённого эталона."""

from io import BytesIO
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import openpyxl
import pytest

from tender.book_choice import book_state, choose_book
from tender.book_comparison import Change, Relation, compare_books
from tender.config import gold_dir
from tender.folder_import import import_tender_folder, load_folder_import
from tender.gold import load_gold
from tender.schema import Category, load_positions
from tender.ui.calculations import _diagnostics


def _header(group="МАТЕРИАЛЫ"):
    return [None, None, group, "Ед. изм.", "Кол-во", "Цена,  без НДС",
            "Стоимость, без НДС", "Сумма, с НДС"]


def _line(n, name=None, qty=None, price=None, note=None):
    return [None, n - 1, name, "шт" if name else None, qty, price,
            f"=E{n}*F{n}", f"=G{n}*1.1", note]


def _save(path, rows, *, cache=None, currency=(), merge=None):
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Мат"
    for row in rows:
        sheet.append(row)
    for address in currency:
        sheet[address].number_format = '#,##0.00 "руб."'
    if merge:
        sheet.merge_cells(merge)
    book.save(path)
    if cache:
        with ZipFile(BytesIO(path.read_bytes())) as src, ZipFile(path, "w") as dst:
            for name in src.namelist():
                data = src.read(name)
                if name == "xl/worksheets/sheet1.xml":
                    xml = ET.fromstring(data)
                    for address, result in cache.items():
                        cell = xml.find(f".//{{*}}c[@r='{address}']")
                        cell.find("{*}v").text = str(result)
                    data = ET.tostring(xml)
                dst.writestr(name, data)
    return path


def test_repeated_headers_reordering_empty_slots_and_prices(tmp_path):
    a = _save(tmp_path / "a.xlsx", [
        _header(), _line(2), _line(3, "Болт", "2,5", 21), _line(4, "Гайка", 3, 5),
        _header("ОБОРУДОВАНИЕ 2"), _line(6, "Привод\tД-3", 1, 150), _line(7),
    ], cache={"G2": 0, "H2": 0, "G7": 0, "H7": 0})
    b = _save(tmp_path / "b.xlsx", [
        _header(), _line(2, "Гайка", 3, 9), _line(3), _line(4, "Болт", 2.5, 6),
        _header("ОБОРУДОВАНИЕ 2"), _line(6, "Привод\tД-3", 1, 75),
    ], cache={"G3": 0, "H3": 0})
    report = compare_books([a, b])
    assert report.selected and report.groups == (report.books,)
    assert len(report.pairs[0].matches) == 3
    assert all(not r.extra and not r.parameters for r in report.selected.rows)
    positions = [r.position for r in report.selected.rows]
    assert positions == load_gold(a, "test").positions
    assert positions[-1].category == Category.EQUIPMENT and positions[-1].mark == "Д-3"
    assert [i.row for i in report.selected.sheets[0].service] == [1, 2, 5, 7]


@pytest.mark.parametrize("change", ["unit", "zero", "price", "note", "other", "missing",
                                    "merge", "wrong-row", "constant", "number-only", "raw"])
def test_similar_but_unsafe_rows_stay_blocked(tmp_path, change):
    slot = _line(3)
    cache = {"G3": 0, "H3": 0}
    merge = None
    if change == "missing":
        del cache["G3"]
    elif change == "merge":
        merge = "C3:D3"
    elif change == "number-only":
        slot, cache = [None, 2], {}
    else:
        index, value = {
            "unit": (3, "м"), "zero": (4, 0), "price": (5, 8),
            "note": (8, "У заказчика"), "other": (0, "Проверить"),
            "wrong-row": (6, "=E2*F2"), "constant": (7, "=0"), "raw": (4, "=0"),
        }[change]
        slot[index] = value
    path = _save(tmp_path / "a.xlsx", [_header(), _line(2, "Трос", 8, 2), slot],
                 cache=cache, merge=merge)
    report = compare_books([path])
    assert not report.options and not report.selected
    assert report.books[0].sheets[0].issues[0].row == 3


@pytest.mark.parametrize("kind", ["money", "qty", "unlabelled", "external", "missing", "unknown"])
def test_only_verified_subtotal_is_service(tmp_path, kind):
    expr = {"qty": "=E4/2", "external": "=Лист2!G4/2", "unknown": "=G4/J3"}.get(kind, "=G4/2")
    cache = {"G3": 0, "H3": 0, "G4": 20}
    if kind != "missing":
        cache["K3"] = 10
    path = _save(tmp_path / "a.xlsx", [
        _header(), _line(2, "Планка", 4, 5), [*_line(3), None, expr],
        [None, None, "Итого", None, 1, "Коэффициент", "=SUM(G2:G3)*E4"],
    ], cache=cache, currency=() if kind == "unlabelled" else ("K3",))
    report = compare_books([path])
    book, = report.options
    assert len(book.rows) == 1
    assert bool(report.selected) == book.comparable == (kind == "money")
    if kind == "money":
        assert any("Пересчёт" in x.reason for x in book.sheets[0].service)
    else:
        issue, = book.sheets[0].review
        assert issue.row == 3 and issue.cells[0][-1] == expr


@pytest.mark.parametrize("column", ["I", "L"])
def test_unknown_parameters_are_visible_even_when_currency_formula_uses_them(tmp_path, column):
    paths = []
    for i, value in enumerate([9, 10]):
        row = _line(2, "Ручка", 2, 70 + i)
        row.extend([f"=F2*{column}2", None, None])
        row[8 if column == "I" else 11] = value
        paths.append(_save(tmp_path / f"{i}.xlsx", [_header(), row], currency=["J2"]))
    report = compare_books(paths)
    assert not report.selected and len(report.options) == 2
    assert report.pairs[0].differences[0].changes == (Change.PARAMETER,)
    for book in report.books:
        assert book.usable and not book.comparable
        assert [c[0] for c in book.rows[0].parameters] == [column]
        assert f"{column}2" in _diagnostics(book)[0]


def test_sections_and_control_quantities_never_replace_items(tmp_path):
    rows = [_header(), _line(2), _line(3, "Скоба", 0, 4, "=E3+E5"),
            _line(4), _line(5, "Скоба", 7, 4)]
    rows[1][2], rows[3][2] = "Зал А", "Зал Б"
    cache = {"G2": 0, "H2": 0, "G4": 0, "H4": 0, "I3": 7}
    path = _save(tmp_path / "a.xlsx", rows, cache=cache)
    other = tmp_path / "b.xlsx"
    other.write_bytes(path.read_bytes())
    report = compare_books([path, other])
    assert len(report.options) == 1 and not report.selected
    assert report.pairs[0].relation == Relation.UNCERTAIN
    sheet, = report.options[0].sheets
    assert [(r.position.section, r.position.quantity) for r in sheet.rows] == [("Зал А", 0), ("Зал Б", 7)]
    assert {issue.row for issue in sheet.review} == {2, 3, 4}
    assert "ноль" in sheet.warnings[0]
    assert sheet.rows[0].parameters[0][-1] == "=E3+E5"
    rows[2][4], rows[4][4] = 7, 0
    _save(other, rows, cache=cache)
    assert [d.changes for d in compare_books([path, other]).pairs[0].differences] == [
        (Change.QUANTITY,), (Change.QUANTITY,),
    ]


def test_manual_choice_round_trip_with_empty_zero_and_supply(tmp_path, monkeypatch):
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path / "store"))
    folder = tmp_path / "Пример"
    docs = folder / "Документы с площадки"
    docs.mkdir(parents=True)
    (docs / "лист.txt").write_text("Пример")
    books = folder / "Расчёты"
    books.mkdir()
    rows = [[*_header(), None, "Объект"],
            [*_line(2, "Трос", None, 5, "Заказчик"), "А", 12],
            [*_line(3, "Трос", 0, 6), "Б"]]
    _save(books / "a.xlsx", rows)
    _save(books / "b.xlsx", [_header(), _line(2, "Трос", 5, 3)])
    report = import_tender_folder(folder)
    assert report == load_folder_import(report.slug)
    assert not report.gold_ready and len(report.options) == 2
    book = report.books[0]
    assert book.usable and not book.comparable and book.sheets[0].review
    assert any("Мат, строка 2" in line and "K2" in line for line in _diagnostics(book))
    choose_book(report.slug, Path("a.xlsx"), book_state(report.slug).revision)
    assert book_state(report.slug).ready
    actual = load_positions(gold_dir() / f"{report.slug}.json").positions
    assert actual == [r.position for r in book.rows]
    assert [(p.site, p.quantity, p.customer_supplied) for p in actual] == [
        ("А", None, True), ("Б", 0, False),
    ]


def test_repeated_header_reassigns_price_note_and_site(tmp_path):
    path = _save(tmp_path / "a.xlsx", [
        [*_header(), "Цена, с НДС"], _line(2, "Клапан", 1, 5, "6 руб."),
        [*_header("Оборудование"), "Примечание", "Объект"],
        [*_line(4, "Клапан", 2, 1, "Поставка заказчика"), "Зал"],
    ])
    report = compare_books([path])
    assert report.selected
    first, second = [r.position for r in report.selected.rows]
    assert [first, second] == load_gold(path, "test").positions
    assert first.note is None and not first.customer_supplied
    assert second.customer_supplied and second.site == "Зал" and second.category == Category.EQUIPMENT


@pytest.mark.parametrize("bad", ["mark", "lost", "conflict", "quantity-title"])
def test_combined_header_does_not_hide_loss_or_site_conflict(tmp_path, bad):
    rows = [[*_header(), None, "Объект"], [None, None, "Объект А"],
            [*_line(3, "Клемма", 2, 3), "Объект А"]]
    if bad == "mark":
        rows[0][3] = "Марка"
    elif bad == "lost":
        rows.append([None, None, "МАТЕРИАЛ покрытия", "м", 1])
    elif bad == "conflict":
        rows[-1][-1] = "Объект Б"
    else:
        rows[2][4] = "Количество уточняется"
    report = compare_books([_save(tmp_path / "a.xlsx", rows)])
    assert not report.options and report.books[0].sheets[0].issues


@pytest.mark.parametrize("extra", [None, 42])
def test_total_conversion_and_unexplained_input(tmp_path, extra):
    path = _save(tmp_path / "a.xlsx", [
        _header(), _line(2, "Уголок", 2, 5),
        [None, None, "Итого", None, 2, "Коэффициент", "=SUM(G2:G2)*E3", "=G3*1.1", extra],
    ], cache={"G3": 20, "H3": 22})
    report = compare_books([path])
    book, = report.options
    assert (report.selected is book) == (extra is None)
    assert len(book.rows) == 1 and book.rows[0].position.quantity == 2
    if extra:
        assert book.sheets[0].review[0].cells == (("I", "", "int", "42"),)


def test_dependency_on_side_data_prevents_automatic_choice(tmp_path):
    path = _save(tmp_path / "a.xlsx", [
        _header(), _line(2, "Муфта", "=K3", 5), [*_line(3), None, "=G4/2"],
        [None, None, "Итого", None, None, None, "=SUM(G2:G3)"],
    ], cache={"G3": 0, "H3": 0, "E2": 1, "K3": 1, "G4": 2}, currency=["K3"])
    report = compare_books([path])
    assert not report.selected and report.options[0].rows[0].position.quantity == 1
    assert "E2" in report.options[0].sheets[0].review[0].reason


@pytest.mark.parametrize("title", ["Сумма количеств", "Стоимость доставки в часах", "Объём"])
def test_non_financial_titles_and_real_addition(tmp_path, title):
    header = _header()
    header[6] = title
    a = _save(tmp_path / "a.xlsx", [header, _line(2, "Кран", 2, 8)])
    b = _save(tmp_path / "b.xlsx", [header, _line(2, "Кран", 2, 9), _line(3, "Кран", 2, 9)])
    report = compare_books([a, b])
    assert all(x.usable and not x.comparable for x in report.books)
    assert not report.selected and report.pairs[0].relation == Relation.RIGHT_CONTAINS
    assert Change.COUNT in report.pairs[0].differences[0].changes
    assert report.books[0].rows[0].parameters[0][1] == title


def test_single_missing_quantity_kept_for_manual_choice(tmp_path):
    path = _save(tmp_path / "a.xlsx", [_header(), _line(2, "Пружина", None, 10)])
    report = compare_books([path])
    assert not report.selected and report.options == report.books
    assert not report.options[0].comparable and report.options[0].rows[0].position.quantity is None
