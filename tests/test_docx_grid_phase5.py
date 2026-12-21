"""Тесты выравнивания строк таблиц Word со сдвигающейся сеткой слитых ячеек."""

from __future__ import annotations

from pathlib import Path

from docx import Document

from tender.extract.docx_tables import extract
from tender.ingest.inventory import DocumentRecord


def _make_doc(path: Path) -> DocumentRecord:
    """Запись описи документа для разбора."""
    return DocumentRecord(path=str(path), ext=".docx", size=0, sha256="")


def _merged_table_doc(path: Path) -> DocumentRecord:
    """Таблица с разными раскладками слитых ячеек в строках.

    Строки 1 и 2 (заголовок и данные) используют одну раскладку: «№» в колонке 0,
    «Наименование» слит над колонками 1-2, «Марка» над 3-4, «Кол-во» в 5,
    «Ед. изм.» в 6. Строки 4 и 5 используют другую раскладку: сдвиг на одну
    колонку. Строка 3 — одна ячейка над всеми колонками.
    """
    document = Document()
    table = document.add_table(rows=5, cols=7)

    # Строка 0: заголовок.
    table.cell(0, 1).merge(table.cell(0, 2))
    table.cell(0, 3).merge(table.cell(0, 4))
    table.cell(0, 0).text = "№"
    table.cell(0, 1).text = "Наименование"
    table.cell(0, 3).text = "Марка"
    table.cell(0, 5).text = "Кол-во"
    table.cell(0, 6).text = "Ед. изм."

    # Строка 1: данные с той же раскладкой.
    table.cell(1, 1).merge(table.cell(1, 2))
    table.cell(1, 3).merge(table.cell(1, 4))
    table.cell(1, 0).text = "1"
    table.cell(1, 1).text = "Шкаф АБ"
    table.cell(1, 3).text = "АБ-1"
    table.cell(1, 5).text = "2"
    table.cell(1, 6).text = "шт"

    # Строка 2: одна ячейка над всеми колонками.
    table.cell(2, 0).merge(table.cell(2, 6))
    table.cell(2, 0).text = "Аппаратура"

    # Строка 3: сдвинутая сетка — слияния на одну колонку левее (0-1 и 2-3),
    # физических ячеек по-прежнему пять, но span'ы другие.
    table.cell(3, 0).merge(table.cell(3, 1))
    table.cell(3, 2).merge(table.cell(3, 3))
    table.cell(3, 0).text = "1"
    table.cell(3, 2).text = "Реле тока"
    table.cell(3, 4).text = "РТ-5"
    table.cell(3, 5).text = "6"
    table.cell(3, 6).text = "шт"

    # Строка 4: та же сдвинутая раскладка, что и у строки 3.
    table.cell(4, 0).merge(table.cell(4, 1))
    table.cell(4, 2).merge(table.cell(4, 3))
    table.cell(4, 0).text = "2"
    table.cell(4, 2).text = "Лампа красная"
    table.cell(4, 4).text = "ЛК-7"
    table.cell(4, 5).text = "8"
    table.cell(4, 6).text = "шт"

    document.save(path)
    return _make_doc(path)


def test_shifted_merged_grid_gives_correct_positions(tmp_path: Path) -> None:
    """Строки со сдвинутой сеткой дают верные наименование, марку, количество и единицу."""
    path = tmp_path / "grid.docx"
    doc = _merged_table_doc(path)

    result = extract(doc, path)

    assert [(p.name, p.mark, p.quantity, p.unit) for p in result.positions] == [
        ("Шкаф АБ", "АБ-1", 2.0, "шт"),
        ("Реле тока", "РТ-5", 6.0, "шт"),
        ("Лампа красная", "ЛК-7", 8.0, "шт"),
    ]
    assert [p.group for p in result.positions] == [None, "Аппаратура", "Аппаратура"]


def test_table_without_merges_is_unchanged(tmp_path: Path) -> None:
    """Таблица без слитых ячеек читается как раньше."""
    path = tmp_path / "plain.docx"
    document = Document()
    table = document.add_table(rows=2, cols=5)
    headers = ("№", "Наименование", "Марка", "Кол-во", "Ед. изм.")
    for index, header in enumerate(headers):
        table.cell(0, index).text = header
    values = ("1", "Кабель ВВГнг", "ВВГнг-3", "10", "м")
    for index, value in enumerate(values):
        table.cell(1, index).text = value
    document.save(path)

    doc = _make_doc(path)
    result = extract(doc, path)

    assert [(p.name, p.mark, p.quantity, p.unit) for p in result.positions] == [
        ("Кабель ВВГнг", "ВВГнг-3", 10.0, "м")
    ]
