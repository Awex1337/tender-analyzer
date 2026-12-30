"""Проверка структуры расчётных книг от XLSX до решения о выборе."""

from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import openpyxl
import pytest

from tender.book_comparison import Relation, compare_books
from tender.gold import load_gold

_HEADER = [None, "№", "Наименование", "Ед. изм.", "Количество", None, None, None, None, "Объект"]


def _item(name="Муфта", qty=7, unit="шт", site=None):
    return [None, 1, name, unit, qty, None, None, None, None, site]


def _write(path, *rows, title="Мат", header=_HEADER, merges=(), bounds=None, cached=None, cache_cell="C2"):
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = title
    if header:
        sheet.append(header)
    for row in rows:
        sheet.append(row)
    for ref in merges:
        sheet.merge_cells(ref)
    book.save(path)
    if bounds or cached:
        with ZipFile(BytesIO(path.read_bytes())) as src, ZipFile(path, "w") as dst:
            for name in src.namelist():
                data = src.read(name)
                if name == "xl/worksheets/sheet1.xml":
                    xml = ET.fromstring(data)
                    if bounds:
                        xml.find("{*}dimension").set("ref", bounds)
                    if cached:
                        cell = xml.find(f".//{{*}}c[@r='{cache_cell}']")
                        cell.set("t", "str")
                        cell.find("{*}v").text = cached
                    data = ET.tostring(xml)
                dst.writestr(name, data)
    return path


def _compare(a, b):
    before = [a.read_bytes(), b.read_bytes()]
    report = compare_books([a, b])
    assert report == compare_books([b, a])
    assert before == [a.read_bytes(), b.read_bytes()]
    return report


def test_b1_nonstandard_material_sheet(tmp_path):
    a = _write(tmp_path / "a.xlsx", _item())
    b = _write(tmp_path / "b.xlsx", _item(qty=70), _item("Насос"), title="Материалы")
    report = _compare(a, b)
    assert report.selected is None
    assert not report.books[1].auxiliary and not report.books[1].usable
    assert "Материалы" in report.books[1].exclusion


@pytest.mark.parametrize("cached", [False, True])
def test_b2_site_formula_followed_by_section(tmp_path, cached):
    paths = [
        _write(tmp_path / f"{i}.xlsx", [None, None, f'="{site}"'],
               [None, None, "Электрика"], _item(), cached=site if cached else None)
        for i, site in enumerate(("Объект А", "Объект Б"))
    ]
    report = _compare(*paths)
    assert report.selected is None
    assert report.pairs[0].relation != Relation.EQUAL


def _sites(path, swap=False, **kwargs):
    second, last = ("Зажим", "Кран") if swap else ("Кран", "Зажим")
    return _write(path, _item("Труба", site="Объект А"), _item(second),
                  _item("Хомут", site="Объект Б"), _item(last),
                  merges=("J2:J3", "J4:J5"), **kwargs)


def test_b3_merged_site_changes(tmp_path):
    report = _compare(_sites(tmp_path / "a.xlsx"), _sites(tmp_path / "b.xlsx", swap=True))
    pair, = report.pairs
    assert len(pair.matches) == 2
    assert report.selected is None and pair.relation == Relation.PARTIAL


def test_b4_mark_in_unit_column(tmp_path):
    header = [None, "№", "Наименование", "Марка", "Количество", "Ед. изм."]
    report = _compare(*[
        _write(tmp_path / f"{i}.xlsx", [None, 1, "Кабель", mark, 7, "м"], header=header)
        for i, mark in enumerate(("Т", "ТН"))
    ])
    assert report.selected is None
    assert report.pairs[0].relation == Relation.UNAVAILABLE


def test_b5_understated_row_count(tmp_path):
    a = _write(tmp_path / "a.xlsx", _item())
    b = _write(tmp_path / "b.xlsx", _item(), _item("Насос"), bounds="A1:J2")
    report = _compare(a, b)
    assert report.selected is None
    assert report.pairs[0].relation == Relation.RIGHT_CONTAINS
    assert [p.name for p in load_gold(b, "test").positions] == ["Муфта", "Насос"]


def test_b5_understated_column_count(tmp_path):
    a = _write(tmp_path / "a.xlsx", _item(site="А"), bounds="A1:E2")
    b = _write(tmp_path / "b.xlsx", _item(site="Б"), bounds="A1:E2")
    report = _compare(a, b)
    assert report.selected is None
    assert report.pairs[0].relation == Relation.DISJOINT


@pytest.mark.parametrize(("title", "header", "rows", "suspect"), [
    ("Перечень", _HEADER, [_item()], True),
    ("Другой лист", None, [_item(), _item("Насос", "70")], True),
    ("Ведомость материалов", None, [_item()], True),
    ("Склад", ["Наименование", "Кол-во", "Единица"], [["Труба", 5, "м"]], True),
    ("Материалы", None, [["Примечания к расчёту"]], False),
    ("Справка", None, [_item()], False),
    ("Индексы", None, [["Год", "Индекс"], [2025, 1], [2026, 2]], False),
    ("Форма", _HEADER, [], False),
])
def test_b1_signs_of_materials(tmp_path, title, header, rows, suspect):
    a = _write(tmp_path / "a.xlsx", _item())
    b = _write(tmp_path / "b.xlsx", *rows, title=title, header=header)
    report = _compare(a, b)
    candidate = report.books[1]
    assert candidate.readable and not candidate.sheets
    assert candidate.auxiliary != suspect
    assert (report.selected is None) == suspect
    if suspect:
        sheet, = candidate.possible_materials
        assert sheet.name == title
        assert len(sheet.issues) == len(rows)
        assert sheet.issues[0].row == (2 if header else 1)
        assert sheet.issues[0].cells


def test_b1_standard_book_with_unrelated_sheet(tmp_path):
    path = _write(tmp_path / "a.xlsx", _item())
    book = openpyxl.load_workbook(path)
    book.create_sheet("Индексы").append(["Год", "Индекс"])
    book.save(path)
    assert compare_books([path]).selected.path == path


def test_b2_same_object_from_cache_and_text(tmp_path):
    section = [None, None, "Электрика"]
    a = _write(tmp_path / "a.xlsx", [None, None, '="Объект А"'], section, _item(), cached="Объект А")
    b = _write(tmp_path / "b.xlsx", [None, None, "Объект А"], section, _item())
    report = _compare(a, b)
    assert report.selected and report.pairs[0].relation == Relation.EQUAL
    row, = report.books[0].rows
    assert row.position.site == "Объект А" and row.position.section == "Электрика"
    assert row.site_source.ref == "C2" and row.site_source.raw == '="Объект А"'
    assert row.site_source.cached == "Объект А"


def test_b2_no_evaluation_even_for_literal(tmp_path):
    path = _write(tmp_path / "a.xlsx", [None, None, '="Объект А"'], _item())
    report = compare_books([path])
    assert not report.selected
    issue, = report.books[0].sheets[0].issues
    assert issue.row == 2 and "C2" in issue.reason
    assert issue.cells[0][-1] == '="Объект А"'


def test_b3_merged_and_explicit_objects_are_equal(tmp_path):
    a = _sites(tmp_path / "a.xlsx")
    b = _write(tmp_path / "b.xlsx", _item("Кран", site="Объект А"), _item("Труба", site="Объект А"),
               _item("Хомут", site="Объект Б"), _item("Зажим", site="Объект Б"))
    report = _compare(a, b)
    assert report.selected and len(report.pairs[0].matches) == 4
    assert [r.site_source.ref for r in report.books[0].rows] == ["J2:J3"] * 2 + ["J4:J5"] * 2


def test_b3_no_fill_beyond_merge(tmp_path):
    path = _write(tmp_path / "a.xlsx", _item(site="А"), _item(), _item(), [],
                  [None, None, "Электрика"], _item(), merges=("J2:J3",))
    sheet = compare_books([path]).books[0].sheets[0]
    assert [r.position.site for r in sheet.rows] == ["А", "А", None, None]
    assert sheet.rows[-1].position.section == "Электрика"


@pytest.mark.parametrize("middle", [[], [None, None, "Электрика"]])
def test_b3_merge_across_gap_or_section_requires_review(tmp_path, middle):
    path = _write(tmp_path / "a.xlsx", _item(site="А"), middle, _item(), merges=("J2:J4",))
    report = compare_books([path])
    assert not report.selected and "J2:J4" in report.books[0].exclusion
    assert report.books[0].rows[-1].position.site is None


@pytest.mark.parametrize("ref", ["J2:K3", "J2:J3"])
def test_b3_ambiguous_or_empty_merge(tmp_path, ref):
    a = _write(tmp_path / "a.xlsx", _item(site="А" if "K" in ref else None), _item(), merges=(ref,))
    report = compare_books([a])
    assert not report.selected and ref in report.books[0].exclusion


@pytest.mark.parametrize("title", ["Ед.", "Ед.изм.", "Единица измерения", "Ед. измер."])
def test_b4_standard_units_still_normalized(tmp_path, title):
    header = [None, "№", "Наименование", title, "Кол-во", "Цена"]
    report = _compare(*[
        _write(tmp_path / f"{i}.xlsx", _item(unit=unit), header=header)
        for i, unit in enumerate(("Т", "ТН"))
    ])
    assert report.selected and report.pairs[0].relation == Relation.EQUAL


@pytest.mark.parametrize("title", ["Марка", "Характеристика", "Тип", "Артикул"])
def test_b4_invalid_layout_preserves_source_cells(tmp_path, title):
    header = [None, "№", "Наименование", title, "Количество", "Ед. изм."]
    path = _write(tmp_path / "a.xlsx", [None, 1, "Кабель", "ТН", 7, "м"], header=header)
    report = compare_books([path])
    sheet, = report.books[0].sheets
    assert not report.selected and not sheet.rows
    assert "D1" in sheet.issues[0].reason
    assert sheet.issues[1].row == 2
    assert ("D", title, "str", "ТН") in sheet.issues[1].cells
    assert ("F", "Ед. изм.", "str", "м") in sheet.issues[1].cells


@pytest.mark.parametrize("bounds", ["A1:A1", "A1:XFD1048576"])
def test_b5_full_import_despite_incorrect_dimensions(tmp_path, bounds):
    a = _sites(tmp_path / "a.xlsx", bounds=bounds)
    b = _sites(tmp_path / "b.xlsx")
    report = _compare(a, b)
    assert report.selected.path == a
    assert len(report.pairs[0].matches) == 4
    imported = load_gold(a, "test").positions
    assert [(p.name, p.quantity, p.site, p.sources[0].row) for p in imported] == [
        (r.position.name, r.position.quantity, r.position.site, r.position.sources[0].row) for r in report.selected.rows
    ]


def test_b3_numeric_merged_object_and_following_column(tmp_path):
    header = [*_HEADER, "Исполнение"]
    first = [*_item("Труба", site=12), "А"]
    second = [*_item("Кран"), "Б"]
    a = _write(tmp_path / "a.xlsx", first, second, header=header, merges=("J2:J3",))
    b = _write(tmp_path / "b.xlsx", first, [*_item("Кран", site=12), "Б"], header=header)
    report = _compare(a, b)
    assert report.selected and report.pairs[0].relation == Relation.EQUAL


def test_b3_merge_from_header_into_data(tmp_path):
    path = _write(tmp_path / "a.xlsx", _item(), _item(), merges=("J1:J3",))
    report = compare_books([path])
    assert not report.selected and "J1:J3" in report.books[0].exclusion


def test_b4_changed_layout_after_standard_table(tmp_path):
    header = [None, "№", "Наименование", "Марка", "Количество", "Ед. изм."]
    path = _write(tmp_path / "a.xlsx", _item(), header, [None, 1, "Кабель", "Т", 7, "м"])
    report = compare_books([path])
    assert not report.selected and "D3" in report.books[0].exclusion
    assert {issue.row for issue in report.books[0].sheets[0].issues} == {1, 2, 3, 4}


def _cli_import(path, output):
    from tender.cli import main
    from tender.schema import load_positions

    assert main(["gold", "--book", str(path), "--tender", "test", "--out", str(output)]) == 0
    return load_positions(output).positions


@pytest.mark.parametrize("kind", ["merged", "explicit", "formula", "text", "numeric"])
def test_b6_selected_sites_survive_cli_and_json(tmp_path, kind):
    a, b = tmp_path / "a.xlsx", tmp_path / "b.xlsx"
    if kind in ("merged", "explicit"):
        _sites(a if kind == "merged" else b)
        expected = [("Труба", "Объект А"), ("Кран", "Объект А"),
                    ("Хомут", "Объект Б"), ("Зажим", "Объект Б")]
        _write(b if kind == "merged" else a, *[_item(name, site=site) for name, site in expected])
    elif kind == "numeric":
        _write(a, _item(site=12), _item("Кран"), merges=("J2:J3",))
        _write(b, _item(site=12), _item("Кран", site=12))
        expected = [("Муфта", "12"), ("Кран", "12")]
    else:
        section = [None, None, "Электрика"]
        _write(a if kind == "formula" else b, [None, None, '="Объект А"'], section,
               _item(), cached="Объект А")
        _write(b if kind == "formula" else a, [None, None, "Объект А"], section, _item())
        expected = [("Муфта", "Объект А")]
    before = [a.read_bytes(), b.read_bytes()]
    report = _compare(a, b)
    assert report.selected.path == a and len(report.pairs[0].matches) == len(expected)
    assert [(r.position.name, r.position.site) for r in report.selected.rows] == expected
    imported = _cli_import(report.selected.path, tmp_path / "new.json")
    assert [(p.name, p.site) for p in imported] == expected
    assert imported == [r.position for r in report.selected.rows]
    assert [a.read_bytes(), b.read_bytes()] == before


def test_b6_create_replace_and_preserve_previous_gold(tmp_path, monkeypatch):
    from tender.schema import load_positions
    from tender.tender_files import replace_book
    from tender.workspace import create_tender

    root = tmp_path / "data"
    monkeypatch.setenv("TENDER_DATA_DIR", str(root))
    a = _sites(tmp_path / "first.xlsx")
    b = _sites(tmp_path / "second.xlsx", swap=True)
    before = [a.read_bytes(), b.read_bytes()]
    report = _compare(a, b)
    assert report.selected is None
    slug = create_tender("Пример", [("лист.pdf", BytesIO(b"pdf"))],
                         book=(a.name, BytesIO(before[0])))
    gold = root / "gold" / f"{slug}.json"
    first = gold.read_bytes()
    assert [(p.name, p.site) for p in load_positions(gold).positions] == [
        ("Труба", "Объект А"), ("Кран", "Объект А"),
        ("Хомут", "Объект Б"), ("Зажим", "Объект Б"),
    ]
    replace_book(slug, b.name, BytesIO(before[1]))
    assert [(p.name, p.site) for p in load_positions(gold).positions] == [
        ("Труба", "Объект А"), ("Зажим", "Объект А"),
        ("Хомут", "Объект Б"), ("Кран", "Объект Б"),
    ]
    assert any(p.read_bytes() == first for p in root.rglob(gold.name) if p != gold)
    assert [a.read_bytes(), b.read_bytes()] == before


def test_b6_no_object_keeps_other_fields(tmp_path):
    path = _write(tmp_path / "a.xlsx", [None, None, "ОБОРУДОВАНИЕ 1"],
                  [None, None, "Зал"], *[[None, 1, "Реле\tР-1", "шт.", "2,5",
                                          None, None, None, "Заказчик"]] * 2)
    positions = _cli_import(path, tmp_path / "gold.json")
    assert [p.sources[0].row for p in positions] == [4, 5]
    for p in positions:
        assert p.site is None and p.section == "Зал" and p.group == "ОБОРУДОВАНИЕ 1"
        assert p.category.value == "equipment" and p.customer_supplied
        assert (p.name, p.mark, p.unit_raw, p.unit) == ("Реле", "Р-1", "шт.", "шт")
        assert p.quantity == 2.5 and p.sources[0].gold_quantity.raw == "2,5"


@pytest.mark.parametrize("kind", ["formula", "column_formula", "gap", "conflict"])
def test_b6_no_unconfirmed_site_in_json(tmp_path, kind):
    path = tmp_path / "a.xlsx"
    if kind == "formula":
        _write(path, [None, None, '="Объект А"'], [None, None, "Зал"], _item())
    elif kind == "column_formula":
        _write(path, _item(site='="Объект А"'))
    elif kind == "gap":
        _write(path, _item(site="А"), [], _item(), merges=("J2:J4",))
    else:
        _write(path, [None, None, "Объект А"], _item(site="Объект Б"))
    assert compare_books([path]).selected is None
    positions = _cli_import(path, tmp_path / "gold.json")
    assert positions and all(p.site is None for p in positions)


def test_b6_import_stops_at_end_of_merge(tmp_path):
    path = _write(tmp_path / "a.xlsx", _item(site=5), _item(), _item(), merges=("J2:J3",))
    assert [p.site for p in _cli_import(path, tmp_path / "gold.json")] == ["5", "5", None]


def _check_imports(path, expected, tmp_path, monkeypatch):
    from tender.schema import load_positions
    from tender.tender_files import replace_book
    from tender.workspace import create_tender

    root = tmp_path / "data"
    monkeypatch.setenv("TENDER_DATA_DIR", str(root))
    data = path.read_bytes()
    cli = _cli_import(path, tmp_path / "out.json")
    slug = create_tender("Пример", [("лист.pdf", BytesIO(b"pdf"))],
                         book=(path.name, BytesIO(data)))
    gold = root / "gold" / f"{slug}.json"
    created = load_positions(gold).positions
    replace_book(slug, path.name, BytesIO(data))
    replaced = load_positions(gold).positions
    assert path.read_bytes() == data
    report = compare_books([path])
    for positions in (cli, created, replaced, [r.position for r in report.books[0].rows]):
        assert [(p.sources[0].row, p.name, p.site) for p in positions] == expected
    return report


def test_b61_numbered_object(tmp_path, monkeypatch):
    path = _write(tmp_path / "a.xlsx", [None, None, "Объект А"], _item("Труба"),
                  [None, 2, "Объект Б"], _item("Кран"))
    report = _check_imports(path, [(3, "Труба", "Объект А"), (5, "Кран", "Объект Б")],
                            tmp_path, monkeypatch)
    assert report.selected.rows[1].position.section == "Объект Б"


@pytest.mark.parametrize("kind", ["formula", "error", "gap"])
def test_b62_invalid_merge(tmp_path, monkeypatch, kind):
    value = {"formula": '="Объект Б"', "error": "#REF!", "gap": "Объект Б"}[kind]
    gap = [[]] if kind == "gap" else []
    end = 4 + len(gap)
    path = _write(tmp_path / "a.xlsx", [None, None, "Объект А"], _item("Труба", site=value),
                  *gap, _item("Кран"), merges=(f"J3:J{end}",),
                  cached="Объект Б" if kind == "formula" else None, cache_cell="J3")
    report = _check_imports(path, [(3, "Труба", None), (end, "Кран", None)], tmp_path, monkeypatch)
    assert report.selected is None and f"J3:J{end}" in report.books[0].exclusion


@pytest.mark.parametrize("number", [None, 2, "2."])
def test_b61_object_then_subsection(tmp_path, monkeypatch, number):
    path = _write(tmp_path / "a.xlsx", [None, None, "Объект А"],
                  [None, number, "Объект Б"], [None, number, "Электрика"], _item("Кран"))
    report = _check_imports(path, [(5, "Кран", "Объект Б")], tmp_path, monkeypatch)
    assert report.books[0].rows[0].position.section == "Электрика"


@pytest.mark.parametrize("title", ["Объект:", '="Объект Б"', "#REF!"])
def test_b61_uncertain_heading_clears_previous(tmp_path, monkeypatch, title):
    path = _write(tmp_path / "a.xlsx", [None, None, "Объект А"], [None, 2, title], _item("Кран"))
    report = _check_imports(path, [(4, "Кран", None)], tmp_path, monkeypatch)
    assert not report.selected and "C3" in report.books[0].exclusion


def test_b62_inheritance_resumes_outside_invalid_range(tmp_path, monkeypatch):
    path = _write(tmp_path / "a.xlsx", [None, None, "Объект А"],
                  _item("Труба", site="#REF!"), _item("Кран"), _item("Реле"),
                  [None, 2, "Объект Б"], _item("Щит", site="Объект Б"), _item("Зажим"),
                  merges=("J3:J4", "J7:J8"))
    report = _check_imports(path, [
        (3, "Труба", None), (4, "Кран", None), (5, "Реле", "Объект А"),
        (7, "Щит", "Объект Б"), (8, "Зажим", "Объект Б"),
    ], tmp_path, monkeypatch)
    assert not report.selected


def _two_sites(path, first, second, quantities):
    return _write(path, [None, 1, first], _item("Кран", quantities[0]),
                  [None, 2, second], _item("Кран", quantities[1]))


@pytest.mark.parametrize("title", ["Объект —", "Объект № ___"])
def test_b63_swapped_under_empty_headings(tmp_path, monkeypatch, title):
    a = _two_sites(tmp_path / "a.xlsx", title, title, (7, 10))
    b = _two_sites(tmp_path / "b.xlsx", title, title, (10, 7))
    report = _compare(a, b)
    assert report.selected is None
    assert report.pairs[0].relation == Relation.UNAVAILABLE
    for book in report.books:
        assert [issue.row for issue in book.sheets[0].issues] == [2, 4]
        assert [r.position.site for r in book.rows] == [None, None]
    _check_imports(a, [(3, "Кран", None), (5, "Кран", None)], tmp_path, monkeypatch)


@pytest.mark.parametrize("title", [
    "Объект -", "Объект –", "Объект —", "Объект №", "Объект № ___", "Объект ______",
    "Объект ...", "Объект___", "Объект : №\u00a0 / — (___) …", "Объект ***",
])
def test_b63_placeholder_resets_until_next_site(tmp_path, title):
    path = _write(tmp_path / "a.xlsx", [None, None, "Объект А"], _item("Труба"),
                  [None, 2, title], [None, None, "Зал"], _item("Кран"),
                  [None, 3, "Объект Б"], [None, None, "Секция"], _item("Реле"))
    report = compare_books([path])
    assert not report.selected and "C4" in report.books[0].exclusion
    imported = _cli_import(path, tmp_path / "out.json")
    assert [p.site for p in imported] == ["Объект А", None, "Объект Б"]
    assert [p.sources[0].row for p in imported] == [3, 6, 9]


@pytest.mark.parametrize("first,second", [
    ("Объект А", "Объект Б"), ("Объект № 1", "Объект 2"),
    ("Объект А-1", "Объект 12Б"), ("Объект «Зал — 2»", "Объект Северо-Запад / 5"),
])
def test_b63_real_names_preserved_and_quantities_bound(tmp_path, first, second):
    a = _two_sites(tmp_path / "a.xlsx", first, second, (7, 10))
    b = _two_sites(tmp_path / "b.xlsx", first, second, ("7", "10"))
    equal = _compare(a, b)
    assert equal.selected and len(equal.pairs[0].matches) == 2
    imported = _cli_import(equal.selected.path, tmp_path / "out.json")
    assert [(p.site, p.quantity) for p in imported] == [(first, 7), (second, 10)]
    _two_sites(b, first, second, (10, 7))
    changed = _compare(a, b)
    assert not changed.selected and changed.pairs[0].relation == Relation.SAME_ITEMS
    assert len(changed.pairs[0].differences) == 2


@pytest.mark.parametrize("kind", ["column", "merge", "cached"])
def test_b63_other_site_sources(tmp_path, kind):
    path = tmp_path / "a.xlsx"
    if kind == "cached":
        _write(path, [None, 1, '="Объект —"'], _item(), cached="Объект —")
    elif kind == "merge":
        _write(path, _item(site="№ ___"), _item(), merges=("J2:J3",))
    else:
        _write(path, _item(site="Объект ..."))
    report = compare_books([path])
    assert not report.selected and report.books[0].sheets[0].issues
    imported = _cli_import(path, tmp_path / "out.json")
    assert imported and all(p.site is None for p in imported)
