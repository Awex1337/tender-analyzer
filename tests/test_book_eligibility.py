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


def _example_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path / "store"))
    folder = tmp_path / "Пример"
    docs = folder / "Документы с площадки"
    docs.mkdir(parents=True)
    (docs / "лист.txt").write_text("Пример")
    books = folder / "Расчёты"
    books.mkdir()
    return books


@pytest.mark.parametrize("kind", ["formula", "number", "site"])
def test_combined_header_values_remain_available_for_review(tmp_path, kind):
    paths = []
    for i in [1, 2]:
        if kind == "site":
            extra = ["Объект", f"Корпус {i}"]
        else:
            extra = ["Количество с запасом", f"=E2+{i}" if kind == "formula" else i]
        paths.append(_save(tmp_path / f"{i}.xlsx", [
            [*_header(), *extra], _line(2, "Кронштейн", 4, 5),
        ], cache={"J1": 4 + i} if kind == "formula" else None))
    report = compare_books(paths)
    assert not report.selected and len(report.options) == 2
    assert report.pairs[0].relation == Relation.UNCERTAIN
    for i, book in enumerate(report.books, 1):
        assert book.usable and not book.comparable
        assert book.rows[0].position.quantity == 4 and book.rows[0].position.site is None
        issue, = book.sheets[0].review
        assert issue.row == 1 and [c[0] for c in issue.cells] == ["I", "J"]
        message, = _diagnostics(book)
        assert "Мат, строка 1" in message and "J1" in message
        if kind == "formula":
            assert f"=E2+{i}" in message and f"J1 = {4 + i}" in message


def test_combined_header_regular_columns_still_equal(tmp_path):
    report = compare_books([
        _save(tmp_path / f"{i}.xlsx", [
            [*_header(), "Цена с НДС", "Примечание", "Объект"],
            [*_line(2, "Опора", 3, 10 + i, 20 + i), "Упаковать", "Зал"],
        ]) for i in [1, 2]
    ])
    assert report.selected and report.pairs[0].relation == Relation.EQUAL
    assert report.selected.rows[0].position.site == "Зал"


@pytest.mark.parametrize("label", ["Всего", "Итого:"])
@pytest.mark.parametrize("value", [7, "=SUM($E$2:$E$3)"])
def test_confirmed_total_and_signed_note_in_automatic_and_manual_json(
    tmp_path, monkeypatch, label, value,
):
    books = _example_folder(tmp_path, monkeypatch)
    for i, path in enumerate(["a.xlsx", "b.xlsx"]):
        _save(books / path, [
            [*_header(), "Цена с НДС", "Примечание"],
            [*_line(2, "Скоба", 4, 10 + i, 12 + i), "Поставка заказчика"],
            _line(3, "Метиз", 3, 7, 9), [None, None, label, "шт", value],
        ], cache={"E4": 7} if isinstance(value, str) else None)
    report = import_tender_folder(books.parent)
    assert report.gold_ready and report.selected == Path("a.xlsx")
    assert report == load_folder_import(report.slug)
    for book in report.books:
        if book.path != report.selected:
            choose_book(report.slug, book.path, book_state(report.slug).revision)
            assert book_state(report.slug).manual
        actual = load_positions(gold_dir() / f"{report.slug}.json").positions
        assert actual == [r.position for r in book.rows] == load_gold(books / book.path, "demo").positions
        assert [(p.sources[0].row, p.quantity) for p in actual] == [(2, 4), (3, 3)]
        assert actual[0].note == "Поставка заказчика" and actual[0].customer_supplied
        assert not actual[1].customer_supplied and not book.rows[0].extra
        total, = [issue for issue in book.sheets[0].service if issue.row == 4]
        assert total.cells[-1][-1] == str(value)


@pytest.mark.parametrize("title", ["Всего", "Итого", "Всего материалов", "Итого материалов"])
@pytest.mark.parametrize("kind", ["wrong", "mixed", "unknown", "range", "gap", "cache", "note"])
def test_uncertain_total_cannot_create_gold(tmp_path, monkeypatch, title, kind):
    books = _example_folder(tmp_path, monkeypatch)
    path = books / "sum.xlsx"
    rows = [_header(), _line(2, "Стойка", 4, 1), _line(3, "Опора", 3, 1),
            [None, None, title, "шт", 7]]
    if kind == "wrong":
        rows[-1][4] = 8
    elif kind == "mixed":
        rows[1][3] = "м"
    elif kind == "unknown":
        rows[2][4] = None
    elif kind == "range":
        rows[-1][4] = "=SUM(E1:E3)"
    elif kind == "gap":
        rows.insert(2, [])
    elif kind == "cache":
        rows[-1][4] = "=SUM(E2:E3)"
    else:
        rows[-1].extend([None, None, None, "Заказчик"])
    _save(path, rows, cache={"E4": 7} if kind == "range" else None)
    report = import_tender_folder(books.parent)
    assert not report.options and not report.selected and not report.gold_ready
    assert report.books[0].sheets[0].issues[0].row == len(rows)
    assert not (gold_dir() / f"{report.slug}.json").exists()
    with pytest.raises(ValueError, match="итог количества"):
        load_gold(path, "demo")


@pytest.mark.parametrize("name", [
    "Всего", "Итого", "Всего деталей в наборе", "Итого деталей в наборе", "Итоговый модуль",
])
def test_real_items_with_total_word_are_preserved(tmp_path, name):
    path = _save(tmp_path / "a.xlsx", [_header(), _line(2, name, 5, 10)])
    assert compare_books([path]).selected.rows[0].position.name == name
    assert load_gold(path, "demo").positions[0].name == name


def test_signed_note_changes_supply_without_changing_composition(tmp_path):
    paths = [_save(tmp_path / f"{i}.xlsx", [
        [*_header(), "Цена с НДС", "Примечание"],
        [*_line(2, "Кожух", 4, 8, 10), note],
        [*_header("ОБОРУДОВАНИЕ 3"), "Примечание", "Цена с НДС"],
        [*_line(4, "Мотор", 1, 13, "Заказчик"), 15],
    ]) for i, note in enumerate(["Поставка заказчика", None])]
    pair, = compare_books(paths).pairs
    assert pair.relation == Relation.SAME_ITEMS
    assert len(pair.matches) == 1 and pair.matches[0][0].position.customer_supplied
    assert pair.differences[0].changes == (Change.CUSTOMER, Change.NOTE)


@pytest.mark.parametrize("kind", ["duplicate", "merge", "missing", "error"])
def test_unsupported_notes_prevent_import(tmp_path, kind):
    header = [*_header(), "Примечание" if kind == "duplicate" else "Цена", "Примечание"]
    note = {"missing": '="Заказчик"', "error": "#REF!"}.get(kind, "Заказчик")
    path = _save(tmp_path / "a.xlsx", [
        header, [*_line(2, "Кран", 3, 2), note], _line(3, "Ввод", 3, 2),
    ], merge="J2:J3" if kind == "merge" else None)
    assert not compare_books([path]).options
    with pytest.raises(ValueError, match="примечани"):
        load_gold(path, "demo")


@pytest.mark.parametrize("kind", ["item", "empty", "total", "lookup"])
def test_nonstandard_sheet_with_one_combined_header(tmp_path, kind):
    a = _save(tmp_path / "a.xlsx", [_header(), _line(2, "Зажим", 4, 7)])
    b = tmp_path / "b.xlsx"
    wb = openpyxl.Workbook()
    sheet = wb.active
    sheet.title = "Лист1"
    if kind == "lookup":
        sheet.append(["Год", "Индекс"])
        sheet.append([2024, 3])
    else:
        sheet.append(_header())
        if kind != "empty":
            sheet.append([None, None, "Зажим" if kind == "item" else "Всего", "шт", 9])
    wb.save(b)
    report = compare_books([a, b])
    other = report.books[1]
    assert not other.usable and report.options == report.books[:1]
    assert other.auxiliary == (kind != "item")
    assert bool(report.selected) == other.auxiliary
    if kind == "item":
        assert other.possible_materials[0].issues[0].row == 2


@pytest.mark.parametrize("unit,qty,valid", [
    ("шт", 1, True), ("шт.", "2", True), ("шт", 0, True),
    ("Марка", "Количество", False), ("Единица", "Цена", False), ("шт", None, False),
])
def test_unnumbered_equipment_or_broken_header(tmp_path, unit, qty, valid):
    path = _save(tmp_path / "a.xlsx", [
        [None, "№", "Наименование", "Единица", "Количество"],
        [None, None, "Оборудование", unit, qty], _line(3, "Труба", 2, 1)[:5],
    ])
    report = compare_books([path])
    assert bool(report.options) == valid
    if valid:
        assert report.selected and report.selected.rows[0].position.name == "Оборудование"
        assert len(load_gold(path, "demo").positions) == 2
    else:
        assert report.books[0].sheets[0].issues


@pytest.mark.parametrize("word", ["Итого", "Всего", "ИТОГО", "ВСЕГО"])
@pytest.mark.parametrize("suffix", [" материалов", " за раздел", ", шт.", " по разделу", " по группе"])
@pytest.mark.parametrize("value", [7, "=SUM(E2:E3)"])
def test_explained_total_and_supply_saved_for_both_choices(tmp_path, monkeypatch, word, suffix, value):
    title = word + suffix
    books = _example_folder(tmp_path, monkeypatch)
    for i, label in enumerate(["Поставка", "Условия поставки"]):
        header = _header("Наименование" if not i else "МАТЕРИАЛЫ")
        _save(books / f"{i}.xlsx", [
            [*header, label], _line(2, "Кольцо", 4, 10, "Заказчик" if not i else "Поставка заказчика"),
            _line(3, "Болт", 3, 5), [None, None, title, "шт", value],
        ], cache={"E4": 7} if isinstance(value, str) else None)
        if not i:
            auto = import_tender_folder(books.parent, "Авто")
            assert auto.gold_ready
            saved = load_positions(gold_dir() / f"{auto.slug}.json").positions
            assert saved == [r.position for r in auto.books[0].rows]
            assert [p.quantity for p in saved] == [4, 3]
            assert saved[0].note == "Заказчик" and saved[0].customer_supplied
    report = import_tender_folder(books.parent)
    assert not report.selected and len(report.options) == 2
    book = report.books[1]
    choose_book(report.slug, book.path, book_state(report.slug).revision)
    saved = load_positions(gold_dir() / f"{report.slug}.json").positions
    assert saved == [r.position for r in book.rows]
    assert [p.quantity for p in saved] == [4, 3]
    assert saved[0].note == "Поставка заказчика" and saved[0].customer_supplied


@pytest.mark.parametrize("name,qty,unit,valid", [
    ("Итоговый блок", 7, "шт", True), ("Итого за секцию", 8, "шт", False),
    ("Итого по узлу", 7, "м", False), ("Итого оборудования", None, "шт", False),
])
def test_explained_total_needs_structure_and_sum(tmp_path, name, qty, unit, valid):
    path = _save(tmp_path / "a.xlsx", [
        _header(), _line(2, "Порт", 4, 1), _line(3, "Плата", 3, 1), [None, None, name, unit, qty],
    ])
    report = compare_books([path])
    if valid:
        assert report.selected and len(report.selected.rows) == 3
        assert load_gold(path, "demo").positions[-1].name == name
    else:
        assert not report.options
        with pytest.raises(ValueError, match="строка 4"):
            load_gold(path, "demo")


@pytest.mark.parametrize("title", ["Цена", "Объект", "Отдел", "Цена поставки"])
def test_non_supply_columns_do_not_set_customer(tmp_path, title):
    path = _save(tmp_path / "a.xlsx", [[*_header(), title], _line(2, "Клапан", 3, 5, "Заказчик")])
    item, = load_gold(path, "demo").positions
    assert item.note is None and not item.customer_supplied
    assert compare_books([path]).books[0].rows[0].extra


def test_supply_headers_shift_and_change_between_versions(tmp_path):
    paths = [_save(tmp_path / f"{i}.xlsx", [
        [None, "№", "МАТЕРИАЛЫ", "Ед.", "Количество", "Поставка"],
        [None, 1, "Кольцо", "шт", 4, note],
        [*_header("Оборудование"), "Цена", "Условия поставки"],
        [*_line(4, "Мотор", 3, 6, 8), "Поставка заказчика"],
        [*_header(), "Примечание"], _line(6, "Фиксатор", 1, 2, "Склад"),
    ]) for i, note in enumerate(["Заказчик", "Склад"])]
    report = compare_books(paths)
    assert not report.selected and len(report.options) == 2
    diff, = report.pairs[0].differences
    assert diff.changes == (Change.CUSTOMER, Change.NOTE)
    for i, path in enumerate(paths):
        assert [p.customer_supplied for p in load_gold(path, "demo").positions] == [not i, True, False]


def test_customer_mention_is_not_proof_of_supply(tmp_path):
    path = _save(tmp_path / "a.xlsx", [
        [*_header(), "Условия поставки"], _line(2, "Кран", 2, 1, "Доставка до склада заказчика"),
    ])
    report = compare_books([path])
    assert not report.options and not report.books[0].rows[0].position.customer_supplied
    with pytest.raises(ValueError, match="I2"):
        load_gold(path, "demo")


@pytest.mark.parametrize("word", ["Всего", "Итого"])
@pytest.mark.parametrize("layout", ["combined", "shifted", "implicit", "total", "no_unit", "no_qty"])
def test_other_sheet_numbered_position_or_total(tmp_path, monkeypatch, word, layout):
    books = _example_folder(tmp_path, monkeypatch)
    _save(books / "a.xlsx", [_header(), _line(2, "Стойка", 4, 5)])
    wb = openpyxl.Workbook()
    sheet = wb.active
    sheet.title = "Лист1"
    name = f"{word} деталей в наборе"
    if layout == "shifted":
        sheet.append(["Наименование", "Количество", "Единица", "№ п/п"])
        sheet.append([name, "9", "шт", "1."])
    else:
        sheet.append([None, None if layout == "implicit" else "№", "МАТЕРИАЛЫ", "Единица", "Количество"])
        sheet.append([None, None if layout == "total" else 1,
                      f"{word} по разделу" if layout == "total" else name,
                      None if layout == "no_unit" else "шт", None if layout == "no_qty" else 9])
    wb.save(books / "b.xlsx")

    report = import_tender_folder(books.parent)
    other = report.books[1]
    suspect = layout in {"combined", "shifted", "implicit"}
    assert report.options == (Path("a.xlsx"),)
    assert other.auxiliary != suspect
    assert report.gold_ready == (gold_dir() / f"{report.slug}.json").exists() == (not suspect)
    if suspect:
        assert report.selected is None
        issue, = other.possible_materials[0].issues
        assert issue.row == 2 and any(cell[-1] == name for cell in issue.cells)
    else:
        assert report.selected == Path("a.xlsx")
