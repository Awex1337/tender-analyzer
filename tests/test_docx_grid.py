"""Вымышленные DOCX со сложной и повреждённой сеткой таблиц."""

from pathlib import Path

import pytest
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from record_helpers import controlled_word_doc, record, unmatched_merge_doc, word_table as _table, wrap_word_cells

from tender.extract import docx_tables, estimate
from tender.extract.left_rows import UNREAD_TABLE
from tender.extract.run import run_extract
from tender.ingest.classify import classify, is_relevant
from tender.ingest.inventory import DocType
from tender.ingest.pipeline import NO_TECH_PART, build_inventory
from tender.ingest.textinfo import extract_head
from tender.preview import docx_table
from tender.schema import load_positions

_HEADER = ("№", "Наименование", "Ед. изм.", "Количество", "Примечание")


def _omit(row, side):
    index = 0 if side == "Before" else -1
    row._tr.remove(row._tr.tc_lst[index])
    prop = OxmlElement("w:grid" + side)
    prop.set(qn("w:val"), "1")
    row._tr.get_or_add_trPr().append(prop)


def test_unmatched_vertical_merge_keeps_inventory_and_extraction(tmp_path, monkeypatch):
    """Продолжение начинается внутри широкой ячейки выше, а не у её границы."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    raw, work = tmp_path / "raw", tmp_path / "work/t"
    raw.mkdir()
    path = raw / "101-ПД-ООС т1.docx"
    unmatched_merge_doc().save(path)

    with pytest.raises(ValueError, match="no `tc` element at grid_offset=6"):
        _ = Document(path).tables[0].rows[2].cells
    fallback, _ = classify(path.stem, path.suffix, "")
    assert fallback == DocType.PROJECT_SECTION and not is_relevant(fallback)
    head = extract_head(path)
    assert head.startswith("Техническое задание\nСледующий раздел")
    assert head.count("Подпись") == 1
    assert extract_head(path, limit=25) == head[:25]
    assert all(text in head for text in ("Лента", "Кнопка", "Провод", "Труба"))
    inventory = build_inventory(raw, work, "t")
    assert NO_TECH_PART not in inventory.warnings
    item, = inventory.documents
    assert item.doc_type == DocType.TECH_PART and item.relevant
    assert any("таблица 1, строка 3, графа 7" in warning for warning in item.warnings)
    result = run_extract("t")
    assert result.per_doc == {path.name: 4}
    assert any("графа 7" in warning for warning in result.warnings)
    items = load_positions(work / "positions.json").positions
    assert [(p.name, p.quantity, p.unit, p.sources[0].table, p.sources[0].row) for p in items] == [
        ("Лента", 4, "м", 1, 2), ("Кнопка", 12, "шт", 1, 3),
        ("Провод", 7, "м", 1, 4), ("Труба", 9, "м", 2, 2),
    ]


def test_valid_merges_and_omitted_edges(tmp_path: Path):
    doc = Document()
    table = _table(
        doc, _HEADER,
        ("1", "Шнур", "м", "8", ""),
        ("", "", "", "", "уточнение"),
        ("", "Лента", "", "5", ""),
        ("", "Панель", "шт", "2", ""),
        ("", "Рейка", "шт", "", ""),
    )
    table.cell(1, 1).merge(table.cell(2, 1))
    table.cell(1, 2).merge(table.cell(3, 2))
    table.cell(1, 3).merge(table.cell(2, 3))
    table.cell(4, 3).merge(table.cell(5, 3))
    for row in table.rows[2:]:
        _omit(row, "Before")
    _omit(table.rows[3], "After")
    path = tmp_path / "grid.docx"
    doc.save(path)
    warnings = []
    head = extract_head(path, warnings=warnings)
    assert not warnings and head.count("Шнур") == 1 and "уточнение" in head
    view = docx_table(path, 1, 4)
    assert view.rows[2] == ["", "Лента", "м", "5", ""]
    found = docx_tables.extract(record(path.name), path)
    assert not found.warnings
    assert [(p.name, p.unit, p.quantity) for p in found.positions] == [
        ("Шнур", "м", 8), ("Лента", "м", 5), ("Панель", "шт", 2), ("Рейка", "шт", None),
    ]


def test_edge_omission_is_not_a_change_of_spans(tmp_path):
    doc = Document()
    table = _table(doc, _HEADER, ("", "Планка", "м", "11", ""))
    table.cell(0, 3).merge(table.cell(0, 4))
    _omit(table.rows[1], "Before")
    path = tmp_path / "edge.docx"
    doc.save(path)
    item, = docx_tables.extract(record(path.name), path).positions
    assert (item.name, item.unit, item.quantity) == ("Планка", "м", 11)


def test_unreadable_width_keeps_text_and_source_without_guessing_columns(tmp_path):
    doc = Document()
    table = _table(
        doc, _HEADER, ("1", "Ключ", "шт", "2", ""),
        ("2", "Зажим", "шт", "14", ""), ("3", "Лента", "м", "5", ""),
    )
    span = table.rows[2]._tr.tc_lst[1].get_or_add_tcPr().get_or_add_gridSpan()
    span.set(qn("w:val"), "bad")
    path = tmp_path / "broken.docx"
    doc.save(path)
    warnings = []
    assert "Зажим\nшт\n14" in extract_head(path, warnings=warnings)
    result = docx_tables.extract(record(path.name), path)
    assert result.warnings == warnings and "строка 3" in warnings[0]
    assert [(p.name, p.quantity) for p in result.positions] == [("Ключ", 2), ("Лента", 5)]
    row, = result.leftovers.rows
    assert (row.table, row.row, row.reason) == (1, 3, UNREAD_TABLE)
    assert "Зажим | шт | 14" in row.text


def test_word_estimate_with_omitted_edges(tmp_path):
    doc = Document()
    doc.add_paragraph("Локальный сметный расчет № 1")
    table = _table(
        doc, ("№", "Обоснование", "Наименование работ и затрат", "Ед. изм.", "Кол-во", "Цена"),
        ("", "ГЭСНм01-01-001-01", "Монтаж полки", "шт", "3", ""),
    )
    _omit(table.rows[1], "Before")
    _omit(table.rows[1], "After")
    path = tmp_path / "estimate.docx"
    doc.save(path)
    result = estimate.extract(record(path.name, DocType.ESTIMATE), path)
    assert not result.warnings
    assert [(p.name, p.unit, p.quantity) for p in result.works] == [("Монтаж полки", "шт", 3)]


def test_merged_names_with_distinct_amounts_and_own_continuation_text(tmp_path):
    doc = Document()
    table = _table(
        doc, _HEADER,
        ("", "Канал", "м", "11", ""),
        ("2", "Лоток", "м", "4", ""),
        ("3", "", "м", "6", ""),
        ("4", "Крепление", "шт", "18", ""),
    )
    table.cell(1, 0).merge(table.cell(1, 1))
    table.cell(2, 1).merge(table.cell(3, 1))
    table.rows[4]._tr.tc_lst[1].vMerge = "continue"
    path = tmp_path / "names.docx"
    doc.save(path)
    result = docx_tables.extract(record(path.name), path)
    assert [(p.name, p.quantity) for p in result.positions] == [
        ("Канал", 11), ("Лоток", 4), ("Лоток", 6), ("Крепление", 18),
    ]
    assert "Крепление" in extract_head(path)


def test_continuation_never_borrows_width_from_above(tmp_path):
    doc = Document()
    table = _table(
        doc, ("№", "Наименование", "Марка", "Ед. изм.", "Кол-во"),
        ("1", "Кабель", "", "м", "8"),
        ("2", "Муфта", "М-2", "шт", "3"),
    )
    table.cell(1, 1).merge(table.cell(1, 2))
    table.rows[2]._tr.tc_lst[1].vMerge = "continue"
    path = tmp_path / "width.docx"
    doc.save(path)
    result = docx_tables.extract(record(path.name), path)
    assert [(p.name, p.mark, p.unit, p.quantity) for p in result.positions] == [
        ("Кабель", None, "м", 8), ("Муфта", "М-2", "шт", 3),
    ]


@pytest.mark.parametrize("label", ["Цена", "Марка"])
def test_horizontal_value_with_another_label_is_not_copied_to_amount(tmp_path, label):
    doc = Document()
    table = _table(
        doc, ("№", "Наименование", "Ед. изм.", label, "Количество"),
        ("1", "Лист", "шт", "120", ""),
    )
    table.cell(1, 3).merge(table.cell(1, 4))
    path = tmp_path / "labels.docx"
    doc.save(path)
    item, = docx_tables.extract(record(path.name), path).positions
    assert (item.name, item.unit, item.quantity) == ("Лист", "шт", None)
    assert "120" in item.sources[0].snippet


@pytest.mark.parametrize("merged", [False, True])
def test_estimate_missing_total_with_and_without_merge(tmp_path, merged):
    """Обычная пустая графа допускает прежний поиск слева, продолжение — нет."""
    doc = Document()
    table = _table(
        doc, ("№", "Шифр", "Наименование работ", "Ед.", "Количество", ""),
        ("", "", "", "", "на единицу", "всего"),
        ("1", "ГЭСН01-01-001-01", "Окраска стен", "м2", "2", "18"),
        ("2", "ГЭСН01-01-002-01", "Окраска пола", "м2", "4", ""),
    )
    if merged:
        table.cell(2, 5).merge(table.cell(3, 5))
    path = tmp_path / "est.docx"
    doc.save(path)
    result = estimate.extract(record(path.name, DocType.ESTIMATE), path)
    first, second = result.works
    assert first.quantity == 18
    assert second.quantity == (None if merged else 4)
    assert "количество в смете" not in second.note
    assert "4" in second.snippet
    assert bool(result.warnings) == merged


@pytest.mark.parametrize("quantity, price", [("1 250,5", "9"), ("2", "0,25")])
def test_short_estimate_keeps_original_work_without_shifted_fields(tmp_path, quantity, price):
    doc = Document()
    table = _table(
        doc, ("Шифр", "Наименование работ", "Ед.", "Объём", "Стоимость"),
        ("ГЭСН01-01-001-01", "Укладка плитки", "м2", quantity, price),
    )
    row = table.rows[1]._tr
    row.remove(row.tc_lst[2])
    path = tmp_path / "estimate.docx"
    doc.save(path)
    result = estimate.extract(record(path.name, DocType.ESTIMATE), path)
    work, = result.works
    assert (work.name, work.unit, work.quantity) == ("Укладка плитки", None, None)
    assert (work.table, work.row) == (1, 2)
    assert work.snippet == f"ГЭСН01-01-001-01 | Укладка плитки | {quantity} | {price}"
    assert "смещение граф" in work.note and "количество в смете" not in work.note


def test_sdt_inventory_and_mixed_cells(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    path = raw / "101-ПД-ООС т1.docx"
    controlled_word_doc().save(path)
    warnings = []
    head = extract_head(path, warnings=warnings)
    assert not warnings
    assert head.splitlines() == [
        "Техническое задание", "№", "Наименование", "Ед. изм.", "Количество",
        "1", "Ролик", "шт", "7", "2", "Лента", "м", "11",
    ]
    item, = build_inventory(raw, tmp_path / "work", "t").documents
    assert item.doc_type == DocType.TECH_PART and item.relevant and not item.warnings
    assert docx_table(path, 1, 1).rows == [["Техническое задание"] * 4]
    result = docx_tables.extract(item, path)
    assert not result.warnings
    assert [(p.name, p.unit, p.quantity) for p in result.positions] == [
        ("Ролик", "шт", 7), ("Лента", "м", 11),
    ]


def test_sdt_vertical_merge_and_inner_table(tmp_path):
    doc = Document()
    table = _table(
        doc, _HEADER, ("1", "Лист", "шт", "3", ""), ("2", "Крюк", "", "8", ""),
    )
    table.cell(1, 2).merge(table.cell(2, 2))
    inner = table.cell(1, 1).add_table(rows=1, cols=2)
    inner.cell(0, 0).text = "Вложенная строка"
    inner.cell(0, 1).text = "999"
    wrap_word_cells(table.rows[1], 1, 2)
    wrap_word_cells(table.rows[2], 2)
    path = tmp_path / "nested.docx"
    doc.save(path)
    head = extract_head(path)
    assert "Вложенная строка" not in head and "999" not in head
    assert head.count("Лист") == 1
    result = docx_tables.extract(record(path.name), path)
    assert not result.warnings
    assert [(p.name, p.unit, p.quantity) for p in result.positions] == [
        ("Лист", "шт", 3), ("Крюк", "шт", 8),
    ]


def test_sdt_estimate(tmp_path):
    doc = Document()
    table = _table(
        doc, ("№", "Обоснование", "Наименование работ и затрат", "Ед.", "Количество", "Цена"),
        ("1", "ГЭСН01-01-001-01", "Окраска стен", "м2", "8", "250"),
    )
    wrap_word_cells(table.rows[0], 0, 6)
    wrap_word_cells(table.rows[1], 2, 3)
    path = tmp_path / "estimate.docx"
    doc.save(path)
    result = estimate.extract(record(path.name, DocType.ESTIMATE), path)
    assert not result.warnings
    assert [(w.name, w.unit, w.quantity) for w in result.works] == [("Окраска стен", "м2", 8)]


@pytest.mark.parametrize("damage", ["span", "wrapper", "missing_content"])
def test_sdt_bad_grid_or_unsupported_wrapper_keeps_diagnostic(tmp_path, damage):
    doc = Document()
    table = _table(
        doc, _HEADER, ("1", "Лист", "шт", "3", "120"), ("2", "Крюк", "шт", "8", ""),
    )
    content = wrap_word_cells(table.rows[1], 2)
    if damage == "span":
        content[0].get_or_add_tcPr().get_or_add_gridSpan().val = 0
    elif damage == "wrapper":
        wrapper = OxmlElement("w:customXml")
        wrapper.append(content[0])
        content.append(wrapper)
    else:
        content.getparent().remove(content)
    path = tmp_path / "bad.docx"
    doc.save(path)
    warnings = []
    head = extract_head(path, warnings=warnings)
    assert "Лист" in head and "Крюк" in head
    assert warnings[0].startswith("не удалось прочитать: DOCX, таблица 1, строка 2")
    result = docx_tables.extract(record(path.name), path)
    assert result.warnings == warnings
    assert [(p.name, p.quantity) for p in result.positions] == [("Крюк", 8)]
    row, = result.leftovers.rows
    assert row.row == 2 and "Лист" in row.text and "120" in row.text
