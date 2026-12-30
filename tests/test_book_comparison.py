"""Сквозные проверки сравнения расчётных книг. Все данные вымышлены."""

from itertools import permutations

import openpyxl
import pytest
from openpyxl.styles import Font

from tender.book_comparison import Change, Relation, compare_books
from tender.gold import RESULT_HEADERS, load_gold
from tender.schema import Category, save_positions


def _item(name="Крепление", qty=3, unit="шт", note=None, extra=None):
    return [name, unit, qty, None, None, None, note, extra]


def _write(path, rows, *, sheets=("Мат",), price=1, header=None, own=False):
    book = openpyxl.Workbook()
    book.remove(book.active)
    for title in sheets:
        sheet = book.create_sheet(title)
        if own:
            sheet.append(RESULT_HEADERS)
        elif header:
            sheet.append(header)
        for n, row in enumerate(rows, 1):
            if isinstance(row, str):
                sheet.append([None, row] if own else [None, None, row])
            elif own:
                sheet.append([n, *row[:3], price, row[6]])
            else:
                sheet.append([None, n, *row])
        sheet["C1"].font = Font(size=10 + price)
    book.save(path)
    return path


def _items(n):
    return [_item(f"Деталь {i}", i) for i in range(1, n + 1)]


def _changes(pair):
    return {change for diff in pair.differences for change in diff.changes}


def test_a_order_prices_format_and_number_type(tmp_path):
    header = [None, "№", "Наименование", "Ед.", "Кол-во", "Цена, руб."]
    paths = []
    for i in range(3):
        rows = [_item("Кран\tТ-2", "2,50" if i else 2.5, "шт." if i else "шт"),
                _item("Труба", 10, "м", 100 + i)]
        rows[0][3] = 50 + i
        paths.append(_write(tmp_path / f"{i}.xlsx", rows[::(-1)**i], header=header, price=i))
    report = compare_books(paths)
    assert report.selected.path == paths[0]
    assert report.groups == (report.books,)
    assert not report.copies
    assert len(report.pairs) == 3
    assert all(p.relation == Relation.EQUAL and len(p.matches) == 2 for p in report.pairs)
    a, b = report.pairs[0].matches[0]
    assert a.position.mark == "Т-2"
    assert a.position.quantity == b.position.quantity == 2.5
    assert a.position.sources[0].gold_quantity.raw == "2.5"
    assert b.position.sources[0].gold_quantity.raw == "2,50"
    for order in permutations(paths):
        assert compare_books(order) == report


def test_b_two_versions_inclusion_no_majority_vote(tmp_path):
    extra = ["ОБОРУДОВАНИЕ 1", _item("Сигнализатор")]
    paths = [_write(tmp_path / f"{i}.xlsx", _items(184) + (extra if i >= 2 else []), price=i)
             for i in range(5)]
    report = compare_books(paths)
    assert [len(g) for g in report.groups] == [2, 3]
    assert len(report.options) == 2 and report.selected is None
    assert len(report.pairs) == 10
    pair = report.pairs[1]
    assert pair.relation == Relation.RIGHT_CONTAINS and len(pair.matches) == 184
    diff, = pair.differences
    assert diff.changes == (Change.ADDED,) and not diff.left
    row, = diff.right
    assert row.position.category == Category.EQUIPMENT
    source, = row.position.sources
    assert (source.file, source.sheet, source.row) == (paths[2].name, "Мат", 186)
    assert compare_books(reversed(paths)) == report


def test_c_auxiliary_is_accounted_for(tmp_path):
    paths = [_write(tmp_path / f"{i}.xlsx", _items(5), price=i) for i in range(3)]
    report = compare_books([*paths, _write(tmp_path / "z.xlsx", _items(1), sheets=("Справка",))])
    assert report.selected.path == paths[0]
    assert report.groups == (report.books[:3],)
    aux = report.books[-1]
    assert aux.auxiliary and "Нет подходящего" in aux.exclusion and not aux.usable
    assert report.pairs[-1].relation == Relation.UNAVAILABLE


def test_d_customer_supply(tmp_path):
    rows = _items(38)
    for row in rows[:3]:
        row[6] = "Поставка заказчика"
    paths = [_write(tmp_path / f"{i}.xlsx", rows, price=i) for i in range(3)]
    report = compare_books(paths)
    assert sum(r.position.customer_supplied for r in report.selected.rows) == 3
    assert report.groups == (report.books,)
    rows[2][6] = None
    _write(paths[2], rows)
    changed = compare_books(paths)
    assert changed.selected is None
    assert Change.CUSTOMER in _changes(changed.pairs[-1])
    assert changed.pairs[-1].differences[0].left[0].position.sources[0].row == 3


def test_e_quantities_and_quality_are_separate_from_selection(tmp_path):
    partial = [4] + [3] * 52 + ["3,0"] * 12 + [None] * 35
    full = [3] * 71 + [0] + ["3,0"] * 28
    paths = [_write(tmp_path / f"{i}.xlsx", [_item(f"Узел {j}", q) for j, q in enumerate(values)],
                    price=i) for i, values in enumerate((partial, full, full))]
    report = compare_books(paths)
    assert report.selected is None and len(report.options) == 2
    assert [len(g) for g in report.groups] == [1, 2]
    first, second, third = (b.sheets[0] for b in report.books)
    assert first.quantities == 65 and first.units == 100
    assert len(first.warnings) == 35 and second.quantities == third.quantities == 100
    pair = report.pairs[0]
    assert pair.relation == Relation.SAME_ITEMS
    assert len(pair.matches) == 64 and len(pair.differences) == 36
    assert _changes(pair) == {Change.UNKNOWN, Change.QUANTITY}
    assert first.rows[71].position.quantity is None
    assert second.rows[71].position.quantity == 0
    assert report.pairs[-1].relation == Relation.EQUAL
    chosen = compare_books(paths[1:]).selected
    assert chosen and "ноль" in chosen.sheets[0].warnings[0]


def test_empty_input_and_auxiliary_only(tmp_path):
    for paths in ([], [_write(tmp_path / "a.xlsx", [], sheets=("Лист1",))]):
        report = compare_books(paths)
        assert not report.groups and not report.selected and not report.options
        assert report.reasons


def test_single_copies_same_names_preserve_files_and_existing_gold(tmp_path):
    first = _write(tmp_path / "a.xlsx", _items(3))
    gold = tmp_path / "gold.json"
    save_positions(gold, load_gold(first, "test"))
    other = tmp_path / "folder" / first.name
    other.parent.mkdir()
    other.write_bytes(first.read_bytes())
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert compare_books([first]).selected.path == first
    report = compare_books([other, first])
    assert report.selected.path == first and report.copies == (report.books,)
    assert report.groups == (report.books,) and report.pairs[0].identical
    assert report.pairs[0].right.path == other
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}


def test_unreadable_unsupported_empty_and_multiple_sheets_block(tmp_path):
    good = _write(tmp_path / "0.xlsx", _items(1))
    broken = tmp_path / "1.xlsx"
    broken.write_bytes(b"broken")
    copy = tmp_path / "2.xlsx"
    copy.write_bytes(broken.read_bytes())
    old = tmp_path / "3.xls"
    old.write_bytes(b"old")
    empty = tmp_path / "4.xlsx"
    empty.touch()
    blank = _write(tmp_path / "5.xlsx", [])
    multi = _write(tmp_path / "6.xlsm", _items(3), sheets=("Мат", "Мат (2)"))
    missing = tmp_path / "7.xlsx"
    files = [good, broken, copy, old, empty, blank, multi, missing]
    report = compare_books(files)
    assert [b.path for b in report.books] == files
    assert report.copies == (report.books[1:3],)
    assert report.options == report.books[:1] and not report.selected
    assert all(b.exclusion and not b.usable for b in report.books[1:])
    assert not report.books[1].readable and report.books[5].readable
    assert [len(s.rows) for s in report.books[6].sheets] == [3, 3]
    assert not report.books[6].rows
    for bad in files[1:]:
        assert compare_books([good, bad]).selected is None


@pytest.mark.parametrize(("a", "b", "change"), [
    (_item(qty=1), _item(qty=1.00001), Change.QUANTITY),
    (_item(qty=None), _item(qty=0), Change.UNKNOWN),
    (_item(qty=None), _item(qty=None), Change.UNKNOWN),
    (_item(qty="=1+2"), _item(qty="=1+2"), Change.UNKNOWN),
    (_item(unit="м"), _item(unit="100 м"), Change.UNIT),
    (_item(unit="м"), _item(unit="км"), Change.UNIT),
    (_item(unit=None), _item(unit=None), Change.NO_UNIT),
    (_item(note="Полимер"), _item(note="Сталь"), Change.NOTE),
    (_item(note="объект: А"), _item(note="объект: Б"), Change.NOTE),
])
def test_unconfirmed_or_changed_values(tmp_path, a, b, change):
    report = compare_books([_write(tmp_path / "a.xlsx", [a]),
                            _write(tmp_path / "b.xlsx", [b], price=2)])
    pair, = report.pairs
    assert change in _changes(pair) and not pair.matches
    assert not report.selected and len(report.groups) == 2
    if change in (Change.UNKNOWN, Change.NO_UNIT):
        assert pair.relation == Relation.UNCERTAIN


def test_identical_copies_do_not_confirm_unknown_quantity(tmp_path):
    path = _write(tmp_path / "a.xlsx", [_item(qty=None)])
    copy = tmp_path / "b.xlsx"
    copy.write_bytes(path.read_bytes())
    report = compare_books([path, copy])
    assert report.pairs[0].identical and report.pairs[0].relation == Relation.UNCERTAIN
    assert report.selected.sheets[0].warnings and len(report.groups) == 2


@pytest.mark.parametrize(("left", "right", "relation", "changes"), [
    ([1, 2], [2, 1], Relation.EQUAL, set()),
    ([1, 2, 2], [1, 2], Relation.LEFT_CONTAINS, {Change.COUNT, Change.MISSING}),
    ([1, 2], [3, 1], Relation.SAME_ITEMS, {Change.QUANTITY}),
    ([1, 2, 5], [5, 3, 4], Relation.UNCERTAIN, {Change.AMBIGUOUS}),
    ([1, 2, 5], [3, 4], Relation.PARTIAL, {Change.COUNT, Change.AMBIGUOUS}),
    ([1, None], [None, 1], Relation.UNCERTAIN, {Change.UNKNOWN}),
])
def test_repeats_consume_every_row_once(tmp_path, left, right, relation, changes):
    paths = [_write(tmp_path / f"{i}.xlsx", [_item(qty=q) for q in values], price=i)
             for i, values in enumerate((left, right))]
    report = compare_books(paths)
    pair, = report.pairs
    assert pair.relation == relation and _changes(pair) == changes
    assert bool(report.selected) == (relation == Relation.EQUAL)
    for index, book in enumerate(report.books):
        rows = [match[index] for match in pair.matches]
        for diff in pair.differences:
            rows.extend(diff.right if index else diff.left)
        assert sorted(r.position.sources[0].row for r in rows) == list(range(1, len(book.rows) + 1))


@pytest.mark.parametrize(("left", "right"), [
    (["Объект А", "Секция 1", _item()], ["Объект Б", "Секция 1", _item()]),
    (["Секция 1", _item()], ["Секция 2", _item()]),
    (["МАТЕРИАЛ", _item()], ["ОБОРУДОВАНИЕ 1", _item()]),
    ([_item("Реле\t1А")], [_item("Реле\t1Б")]),
    ([_item("Кронштейн")], [_item("Кронштэйн")]),
    ([_item("Кран 1")], [_item("Кран 1\"")]),
    ([_item(extra="Вариант А")], [_item(extra="Вариант Б")]),
    ([_item(extra=15)], [_item(extra=25)]),
])
def test_different_composition(tmp_path, left, right):
    report = compare_books([_write(tmp_path / "a.xlsx", left), _write(tmp_path / "b.xlsx", right)])
    pair, = report.pairs
    assert pair.relation == Relation.DISJOINT
    assert _changes(pair) == {Change.ADDED, Change.MISSING}
    assert not report.selected


def test_partial_intersection_same_totals(tmp_path):
    pair, = compare_books([_write(tmp_path / "a.xlsx", [_item(), _item("А")]),
                           _write(tmp_path / "b.xlsx", [_item(), _item("Б")])]).pairs
    assert pair.relation == Relation.PARTIAL and len(pair.matches) == 1


def test_export_layout_prices_and_notes(tmp_path):
    paths = [_write(tmp_path / f"{i}.xlsx", [_item(note="Заказчик")], own=True, price=i)
             for i in range(2)]
    report = compare_books(paths)
    p = report.selected.rows[0].position
    assert p.customer_supplied and p.sources[0].gold_quantity.cell == "D2"
    _write(paths[1], [_item()], own=True)
    assert Change.CUSTOMER in _changes(compare_books(paths).pairs[0])


def test_suspicious_skipped_row_blocks_false_equality_without_changing_import(tmp_path):
    a = _write(tmp_path / "a.xlsx", [_item()])
    b = _write(tmp_path / "b.xlsx", [_item(), _item("Реле", "количество уточняется")])
    assert len(load_gold(b, "test").positions) == 1
    report = compare_books([a, b])
    assert not report.selected and report.pairs[0].relation == Relation.UNAVAILABLE
    issue, = report.books[1].sheets[0].issues
    assert issue.row == 2 and issue.cells[-1][-1] == "количество уточняется"


@pytest.mark.parametrize(("title", "first", "second", "equal"), [
    ("Цена с НДС", "100", "120", True),
    ("Цена", "100 руб.", 120, True),
    ("Цена", "Серия 100", "Серия 120", False),
    ("Объект", 100, 120, False),
    ("Примечание", "100", "120", False),
    ("Примечание", 100, 120, False),
    ("", "100 руб.", 120, True),
    ("", "100", "120", False),
])
def test_column_i_price_requires_evidence(tmp_path, title, first, second, equal):
    header = [None, "№", "Наименование", "Ед.", "Количество", None, None, None, title]
    paths = [_write(tmp_path / f"{i}.xlsx", [_item(note=value)], header=header)
             for i, value in enumerate([first, second])]
    report = compare_books(paths)
    assert bool(report.selected) == equal
    assert (report.pairs[0].relation == Relation.EQUAL) == equal


def test_same_positions_reordered_across_objects_cannot_exchange_quantities(tmp_path):
    a = _write(tmp_path / "a.xlsx", ["Объект 1", "Зал", _item(qty=1),
                                     "Объект 2", "Зал", _item(qty=2)])
    b = _write(tmp_path / "b.xlsx", ["Объект 2", "Зал", _item(qty=2),
                                     "Объект 1", "Зал", _item(qty=1)])
    assert compare_books([a, b]).selected
    _write(b, ["Объект 2", "Зал", _item(qty=1), "Объект 1", "Зал", _item(qty=2)])
    pair, = compare_books([a, b]).pairs
    assert not pair.matches and len(pair.differences) == 2
    assert _changes(pair) == {Change.QUANTITY}


def test_wrong_layout_or_unchecked_formula_not_usable(tmp_path):
    paths = [
        _write(tmp_path / "a.xlsx", [_item(unit=7)]),
        _write(tmp_path / "b.xlsx", [_item(unit="Описание", qty="Данные")]),
        _write(tmp_path / "c.xlsx", [_item(extra="=A1")]),
        _write(tmp_path / "d.xlsx", [_item()], header=[*RESULT_HEADERS[:4], "Расценка"]),
        _write(tmp_path / "e.xlsx", [_item()], header=[None, "№", "Наименование", "Ед.", "Цена"]),
    ]
    report = compare_books(paths)
    assert not report.selected and not report.groups
    assert all(b.readable and b.sheets[0].issues for b in report.books)


def test_same_path_repeated_unknown_remains_unconfirmed(tmp_path):
    path = _write(tmp_path / "a.xlsx", [_item(qty="неизвестно")])
    report = compare_books([path, path])
    assert len(report.books) == len(report.groups) == 2
    assert report.copies == (report.books,)
    assert report.pairs[0].relation == Relation.UNCERTAIN
