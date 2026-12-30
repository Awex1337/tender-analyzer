"""Импорт количеств из синтетических книг с листом «Мат»."""

from datetime import date
from pathlib import Path
from zipfile import ZipFile

import openpyxl
import pytest

from tender.evaluate import evaluate
from tender.gold import RESULT_HEADERS, _parse_quantity, load_gold
from tender.schema import Position, PositionList, load_positions, save_positions


def _book(tmp_path: Path, values: list[object]) -> Path:
    path = tmp_path / "example.xlsx"
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Мат (2)"
    sheet.append([None, None, "МАТЕРИАЛ", None, "100"])
    sheet.append([None, None, "Наименование", "Ед.", "Кол-во"])
    sheet.append([None, None, "Секция 2"])
    for i, value in enumerate(values, 1):
        sheet.append([None, i, "Опора", "шт", value, 999])
    sheet.append([None, None, "Итого", None, "200"])
    book.save(path)
    return path


@pytest.mark.parametrize(("numbers", "texts", "zeros", "unknown"), [(71, 28, 1, 0), (53, 12, 0, 35)])
def test_control_books(tmp_path, numbers, texts, zeros, unknown):
    values = [3] * numbers + [0] * zeros + ["2,5"] * texts + [None] * unknown
    rows = load_gold(_book(tmp_path, values), "test").positions
    assert len(rows) == 100
    assert all(p.section == "Секция 2" and p.group == "МАТЕРИАЛ" for p in rows)
    assert [p.quantity for p in rows] == [
        2.5 if value == "2,5" else value for value in values
    ]
    assert sum(p.quantity is not None for p in rows) == 100 - unknown


@pytest.mark.parametrize(("value", "expected", "warning"), [
    (3, 3, None), (3.125, 3.125, None), (" 42 ", 42, None),
    ("0,125", 0.125, None), ("1234.567", 1234.567, None),
    ("+1 234 567,89", 1234567.89, None), ("1\xa0234.5", 1234.5, None),
    ("2\u202f345,678", 2345.678, None),
    (0, 0, "ноль"), ("0,00", 0, "ноль"), (-1, -1, "отрицательное"),
    ("-2.5", -2.5, "отрицательное"), (None, None, "отсутствует"),
    ("   ", None, "отсутствует"), ("#DIV/0!", None, "ошибка Excel"),
    (True, None, "логическое"), (False, None, "логическое"),
    (date(2026, 1, 1), None, "дата"), ("1,234", None, "неоднозначный"),
    ("-12.345", None, "неоднозначный"), ("12 34", None, "текст"),
    ("1  234", None, "текст"), ("1,234.50", None, "текст"),
    ("1–3", None, "текст"), ("3+4", None, "текст"), ("4 шт", None, "текст"),
    ("М12", None, "текст"), ("3 и 4", None, "текст"), ("NaN", None, "текст"),
    ("Infinity", None, "текст"), ("9007199254740993", None, "точность"),
    ("0.1234567890123456789", None, "точность"), ("9" * 400, None, "диапазона"),
])
def test_cell(tmp_path, caplog, value, expected, warning):
    row, = load_gold(_book(tmp_path, [value]), "test").positions
    assert row.quantity == expected
    source, = row.sources
    info = source.gold_quantity
    assert (source.file, source.sheet, source.row, source.snippet, info.cell) == (
        "example.xlsx", "Мат (2)", 4, "Опора", "E4"
    )
    if isinstance(value, str):
        assert info.raw == value
        assert info.data_type == ("e" if value == "#DIV/0!" else "s")
    if warning:
        assert warning in info.warning
        assert warning in caplog.text and "E4" in caplog.text
    else:
        assert info.warning is None
    assert bool(info.method) == (expected is not None)


@pytest.mark.parametrize("value", [float("inf"), float("-inf"), float("nan")])
def test_non_finite(value):
    # openpyxl сохраняет нечисловые float как пустую ячейку.
    assert _parse_quantity(value, "n")[0] is None


def test_formulas(tmp_path):
    path = _book(tmp_path, ["=1+2", "=4+5", "=1/0"])
    cached = tmp_path / "cached.xlsx"
    with ZipFile(path) as src, ZipFile(cached, "w") as dst:
        for name in src.namelist():
            data = src.read(name)
            if name == "xl/worksheets/sheet1.xml":
                # Намеренно иной результат доказывает, что формула не вычисляется.
                data = data.replace(b"<f>1+2</f><v></v>", b"<f>1+2</f><v>7.5</v>")
                data = data.replace(b'r="E6"><f>1/0</f><v></v>', b'r="E6" t="e"><f>1/0</f><v>#DIV/0!</v>')
            dst.writestr(name, data)
    rows = load_gold(cached, "test").positions
    assert [p.quantity for p in rows] == [7.5, None, None]
    first, empty, error = [p.sources[0].gold_quantity for p in rows]
    assert (first.raw, first.data_type, first.cached, first.cached_type) == ("=1+2", "f", "7.5", "n")
    assert empty.raw == "=4+5" and "без сохранённого" in empty.warning
    assert error.cached == "#DIV/0!" and "ошибка Excel" in error.warning


def test_export_layout(tmp_path):
    book = openpyxl.Workbook()
    book.active.title = "Мат"
    book.active.append(RESULT_HEADERS)
    book.active.append([1, "Опора", "шт", "4,5", 999, "Заказчик"])
    path = tmp_path / "export.xlsx"
    book.save(path)
    row, = load_gold(path, "test").positions
    assert row.quantity == 4.5 and row.customer_supplied
    assert row.sources[0].gold_quantity.cell == "D2"


def test_json_and_evaluation(tmp_path):
    gold = load_gold(_book(tmp_path, [" 1 200,50 "]), "test")
    path = tmp_path / "gold.json"
    save_positions(path, gold)
    restored = load_positions(path)
    assert restored == gold
    assert restored.positions[0].sources[0].gold_quantity.raw == " 1 200,50 "
    pred = PositionList(tender="test", origin="pipeline", positions=[
        Position(name="Опора", quantity=1200.5, unit="шт")
    ])
    assert evaluate(restored, pred).quantity_accuracy == 1


def test_old_json(tmp_path):
    path = tmp_path / "old.json"
    path.write_text('{"tender":"test","origin":"gold","positions":[{"name":"Опора",'
                    '"quantity":null,"sources":[{"file":"old.xlsx","row":4}]}]}', encoding="utf-8")
    row, = load_positions(path).positions
    assert row.quantity is None
    assert row.sources[0].row == 4 and row.sources[0].gold_quantity is None
