"""Сквозная проверка книги результата: экспорт «Мат» и её обратная загрузка."""

from __future__ import annotations

from pathlib import Path

import openpyxl
import pytest

from tender.export.result_xlsx import (
    SHEET_CHECK,
    SHEET_MACHINES,
    SHEET_MAT,
    SHEET_NODES,
    SHEET_REJECTED,
    SHEET_TREE,
    SHEET_WORKS,
    export_result_xlsx,
)
from tender.extract.base import LeftGap
from tender.gold import _is_empty, load_gold
from tender.leftovers import LeftView
from tender.schema import Branch, Category, NodeDetail, Position, RejectedPosition, SourceRef


def make_position(
    name: str,
    *,
    mark: str | None = None,
    unit: str | None = "шт",
    quantity: float | None = 2.0,
    category: Category | None = Category.MATERIAL,
    **kwargs: object,
) -> Position:
    """Позиция с источником в файле результата, чтобы загрузчик её принял."""
    return Position(
        name=name,
        mark=mark,
        unit=unit,
        quantity=quantity,
        category=category,
        sources=[SourceRef(file="result.xlsx", sheet="Мат", row=2)],
        **kwargs,  # type: ignore[arg-type]
    )


def test_export_writes_all_sheets(tmp_path: Path) -> None:
    """Книга содержит лист «Мат» и все рабочие листы."""
    path = export_result_xlsx(
        positions=[make_position("Кабель ВВГнг")],
        rejected=[],
        details=[],
        path=tmp_path / "result.xlsx",
    )

    book = openpyxl.load_workbook(path)
    try:
        assert book.sheetnames == [
            SHEET_MAT,
            SHEET_TREE,
            SHEET_WORKS,
            SHEET_MACHINES,
            SHEET_CHECK,
            SHEET_REJECTED,
            SHEET_NODES,
        ]
    finally:
        book.close()


def test_round_trip_keeps_positions(tmp_path: Path) -> None:
    """Экспорт и повторная загрузка «Мат» сохраняют позиции."""
    positions = [
        make_position("Кабель ВВГнг", mark="3х2,5", unit="м", quantity=120.0),
        make_position("Стеллаж", unit="шт", quantity=4.0, category=Category.EQUIPMENT),
        make_position("Заглушка", unit=None, quantity=1.0, category=None),
    ]
    path = export_result_xlsx(
        positions=positions,
        rejected=[],
        details=[],
        path=tmp_path / "result.xlsx",
    )

    loaded = load_gold(path, tender="тест")

    assert loaded.positions[0].sources[0].row == 3
    # Лист «Мат» пишется группами: сначала оборудование, затем материалы.
    assert [(p.name, p.unit, p.quantity, p.category) for p in loaded.positions] == [
        ("Стеллаж", "шт", 4.0, Category.EQUIPMENT),
        ("Кабель ВВГнг 3х2,5", "м", 120.0, Category.MATERIAL),
        ("Заглушка", None, 1.0, Category.MATERIAL),
    ]


def test_round_trip_keeps_note(tmp_path: Path) -> None:
    """Примечание своей книги читается из её последней колонки."""
    path = export_result_xlsx(
        positions=[make_position("Щит", customer_supplied=True, note="в осях 1-2")],
        rejected=[],
        details=[],
        path=tmp_path / "result.xlsx",
    )

    position = load_gold(path, tender="тест").positions[0]

    assert position.note == "в осях 1-2; оборудование Заказчика"
    assert position.customer_supplied


def test_old_result_book_is_still_read(tmp_path: Path) -> None:
    """Книга прежней версии программы, таблица с колонки B, читается как раньше."""
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = SHEET_MAT
    sheet.append(["", "№", "Наименование", "Единица", "Количество", "Цена", "", "", "Примечание"])
    sheet.append([None, None, "ОБОРУДОВАНИЕ 1"])
    sheet.append([None, 1, "Щит", "шт", 2, None, None, None, "оборудование Заказчика"])
    path = tmp_path / "old.xlsx"
    book.save(path)
    book.close()

    positions = [p for p in load_gold(path, tender="тест").positions if p.name == "Щит"]

    assert [(p.quantity, p.category, p.customer_supplied) for p in positions] == [(2.0, Category.EQUIPMENT, True)]


def test_mat_sheet_layout(tmp_path: Path) -> None:
    """Строки заголовков групп, итоги, пустая единица и пометка Заказчика."""
    positions = [
        make_position("Щит", category=Category.EQUIPMENT, customer_supplied=True),
        make_position("Кабель", unit=None, quantity=None),
    ]
    path = export_result_xlsx(
        positions=positions,
        rejected=[],
        details=[],
        path=tmp_path / "result.xlsx",
    )

    book = openpyxl.load_workbook(path)
    try:
        sheet = book[SHEET_MAT]
        rows = [tuple(row) for row in sheet.iter_rows(values_only=True)]
    finally:
        book.close()

    assert rows == [
        ("№", "Наименование", "Единица", "Количество", "Цена", "Примечание"),
        (None, "ОБОРУДОВАНИЕ 1", None, None, None, None),
        (1, "Щит", "шт", 2, None, "оборудование Заказчика"),
        (None, "ИТОГО", None, 2, None, None),
        (None, "МАТЕРИАЛ", None, None, None, None),
        (1, "Кабель", "—", None, None, None),
        (None, "ИТОГО", None, 0, None, None),
    ]


def test_lists_do_not_name_files(tmp_path: Path) -> None:
    """В самом перечне нет файлов: ни в материалах, ни в работах, ни в машинах."""
    path = export_result_xlsx(
        positions=[
            make_position("Щит", category=Category.EQUIPMENT),
            make_position("Монтаж щита", category=Category.WORK),
            make_position("Автокран", category=Category.MACHINE),
        ],
        rejected=[],
        details=[],
        path=tmp_path / "result.xlsx",
    )

    book = openpyxl.load_workbook(path)
    try:
        for title in (SHEET_MAT, SHEET_WORKS, SHEET_MACHINES):
            cells = [cell for row in book[title].iter_rows(values_only=True) for cell in row]
            assert "Файл" not in cells
            assert not any("result.xlsx" in str(cell) for cell in cells)
    finally:
        book.close()


def test_sheets_are_readable(tmp_path: Path) -> None:
    """На каждом листе таблица с первого столбца, ширина задана, длинный текст переносится."""
    path = export_result_xlsx(
        positions=[
            make_position("Кабель " * 40, qty_conflict=True),
            make_position("Монтаж кабеля", category=Category.WORK),
            make_position("Автокран", category=Category.MACHINE),
        ],
        rejected=[RejectedPosition(position=make_position("Болт"), reason="повтор")],
        details=[NodeDetail(node="Узел 1", count=4.0, position=make_position("Гайка"))],
        path=tmp_path / "result.xlsx",
        left=LeftView(gaps=[LeftGap(file="vor.docx", missing=["7"])]),
    )

    book = openpyxl.load_workbook(path)
    try:
        assert len(book.sheetnames) == 8
        for sheet in book:
            assert sheet.max_row > 1
            assert sheet.freeze_panes == "A2"
            for title in sheet[1]:
                assert title.value
                assert sheet.column_dimensions[title.column_letter].width >= 6
            assert all(cell.alignment.wrap_text for row in sheet.iter_rows() for cell in row)
            # Высота не задана: Excel подбирает её по тексту, и после правки тоже.
            assert all(dimension.height is None for dimension in sheet.row_dimensions.values())
    finally:
        book.close()


def test_check_sheet_lists_suspicious_positions(tmp_path: Path) -> None:
    """На лист «Проверка» попадают позиции с флагами и без количества."""
    path = export_result_xlsx(
        positions=[
            make_position("Балка", flags=["node_multiplied"]),
            make_position("Гайка", quantity=None),
            make_position("Уголок"),
        ],
        rejected=[],
        details=[],
        path=tmp_path / "result.xlsx",
    )

    book = openpyxl.load_workbook(path)
    try:
        rows = list(book[SHEET_CHECK].iter_rows(min_row=2, max_col=4, values_only=True))
    finally:
        book.close()

    assert [row[0] for row in rows] == ["Балка", "Гайка"]
    assert rows[0][3] == "количество умножено на число узлов"
    assert rows[1][3] == "количество не указано"


def test_works_and_machines_have_own_sheets(tmp_path: Path) -> None:
    """Работы и машины стоят на своих листах и не попадают в «Мат» и «Проверку»."""
    path = export_result_xlsx(
        positions=[
            make_position("Щит", category=Category.EQUIPMENT),
            make_position("Монтаж стеллажа", unit="100 шт", category=Category.WORK, group="Демонтаж", flags=["maybe_repeat"]),
            make_position("Проверка изоляции", category=Category.WORK),
            make_position("Автокран", mark="КС-1", category=Category.MACHINE, note="подъём"),
        ],
        rejected=[RejectedPosition(position=make_position("Кабель"), reason="нет в смете")],
        details=[NodeDetail(node="Узел 1", count=4.0, position=make_position("Болт М12", quantity=8.0))],
        path=tmp_path / "result.xlsx",
    )

    book = openpyxl.load_workbook(path)
    try:
        works = list(book[SHEET_WORKS].iter_rows(min_row=1, max_col=7, values_only=True))
        machines = list(book[SHEET_MACHINES].iter_rows(min_row=2, max_col=4, values_only=True))
        supply = [row[0] for row in book[SHEET_MAT].iter_rows(min_row=2, min_col=2, max_col=2, values_only=True)]
        check = list(book[SHEET_CHECK].iter_rows(min_row=2, max_col=1, values_only=True))
        rejected = list(book[SHEET_REJECTED].iter_rows(min_row=2, max_col=4, values_only=True))
        nodes = list(book[SHEET_NODES].iter_rows(min_row=2, max_col=5, values_only=True))
    finally:
        book.close()

    assert works[0][0] == "Вид"
    assert works[1][:4] == ("Демонтаж", "Монтаж стеллажа", "100 шт", 2.0)
    assert works[1][6] == "возможно, повтор"
    # У строки без вида, например добавленной вручную, вид определяется по названию.
    assert works[2][0] == "Пусконаладка и испытания"
    assert len(works) == 3
    assert machines == [("Автокран", "КС-1", 2.0, "подъём")]
    assert "Щит" in supply
    assert not {"Монтаж стеллажа", "Проверка изоляции", "Автокран"} & set(supply)
    assert check == []
    assert rejected[0][:4] == ("Кабель", 2.0, "шт", "нет в смете")
    assert nodes[0][:5] == ("Узел 1", 4.0, "Болт М12", 8.0, "шт")


def test_gold_skips_quantity_header_row(tmp_path: Path) -> None:
    """Строка заголовка таблицы с «кол-во» в колонке количества не становится позицией."""
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Мат"
    # Колонка A пустая: загрузчик читает срез B..I.
    sheet.append([None, None, "МАТЕРИАЛ"])
    sheet.append([None, None, "Наименование", "Ед.", "кол-во, ед."])
    sheet.append([None, None, "Кабель ВВГнг", "м", 5.0])
    path = tmp_path / "gold.xlsx"
    book.save(path)
    book.close()

    loaded = load_gold(path, tender="тест")

    assert [position.name for position in loaded.positions] == ["Кабель ВВГнг"]


def test_round_trip_keeps_positions_without_unit_and_quantity(tmp_path: Path) -> None:
    """Позиции без единицы и без количества переживают экспорт и загрузку «Мат»."""
    positions = [
        make_position("Эмаль желтая", unit=None, quantity=None),
        make_position("Заглушка", unit=None, quantity=1.0),
    ]
    path = export_result_xlsx(
        positions=positions,
        rejected=[],
        details=[],
        path=tmp_path / "result.xlsx",
    )

    loaded = load_gold(path, tender="тест")

    assert [(p.name, p.unit, p.unit_raw, p.quantity) for p in loaded.positions] == [
        ("Эмаль желтая", None, None, None),
        ("Заглушка", None, None, 1.0),
    ]


def test_is_empty_treats_only_none_and_empty_string_as_empty() -> None:
    """Пустая ячейка — ``None`` или пустая строка; тире — не пустая ячейка."""
    assert _is_empty(None) is True
    assert _is_empty("") is True
    assert _is_empty("—") is False


@pytest.mark.parametrize("mark", [None, "3х2,5"])
def test_name_with_mark_is_not_duplicated(tmp_path: Path, mark: str | None) -> None:
    """Марка не повторяется, если она уже есть в наименовании."""
    expected = "Кабель 3х2,5" if mark else "Кабель"
    positions = [make_position("Кабель 3х2,5", mark="3х2,5")] if mark else [make_position("Кабель")]
    path = export_result_xlsx(
        positions=positions,
        rejected=[],
        details=[],
        path=tmp_path / "result.xlsx",
    )

    book = openpyxl.load_workbook(path)
    try:
        rows = list(book[SHEET_MAT].iter_rows(min_row=2, max_col=4, values_only=True))
    finally:
        book.close()

    # Наименование — колонка B; заголовки групп и итоги пропускаем.
    names = [row[1] for row in rows if row[1] not in ("ОБОРУДОВАНИЕ 1", "МАТЕРИАЛ", "ИТОГО")]
    assert names == [expected]


def test_tree_sheet_hides_parts(tmp_path: Path) -> None:
    """На листе «Укрупнённый» все строки на месте, части спрятаны под изделием."""
    def place(row: int) -> list[SourceRef]:
        return [SourceRef(file="spec.docx", table=1, row=row)]

    rows = [make_position(name) for name in ("Щит", "Реле", "Болт", "Труба 50", "Труба 80")]
    for number, row in enumerate(rows, start=1):
        row.sources = place(number)
    rows[1].branch = Branch(title="Щит", table=1, row=1)
    rows[1].category = Category.EQUIPMENT  # часть остаётся у изделия, в какой бы группе ни была
    rows[3].branch = rows[4].branch = Branch(kind="sizes", title="Труба", table=1, row=9)
    path = export_result_xlsx(positions=rows, rejected=[], details=[], path=tmp_path / "result.xlsx")

    book = openpyxl.load_workbook(path)
    try:
        sheet = book[SHEET_TREE]
        lines = [
            (sheet.cell(row, 2).value, sheet.cell(row, 5).value, sheet.row_dimensions[row].hidden)
            for row in range(2, sheet.max_row + 1)
        ]
        assert lines[-6:] == [
            ("Щит", 1, False), ("Реле", None, True), ("Болт", None, False),
            ("Труба", 2, False), ("Труба 50", None, True), ("Труба 80", None, True),
        ]
        assert sheet.sheet_properties.outlinePr.summaryBelow is False
    finally:
        book.close()
