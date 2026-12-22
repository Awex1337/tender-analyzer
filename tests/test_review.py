"""Тесты общих правил ручной проверки позиций."""

from __future__ import annotations

from pathlib import Path

import openpyxl

from tender.export.result_xlsx import SHEET_CHECK, export_result_xlsx
from tender.review import check_reasons, needs_check
from tender.schema import Position


def test_check_reasons_reports_low_confidence() -> None:
    """Уверенность ниже порога попадает в причины проверки."""
    position = Position(name="Кабель", confidence=0.59, quantity=1)

    assert check_reasons(position) == ["уверенность 0.59"]


def test_needs_check_is_false_for_confident_position_with_quantity() -> None:
    """Позиция с достаточной уверенностью и количеством не требует проверки."""
    position = Position(name="Кабель", confidence=0.6, quantity=1)

    assert needs_check(position) is False


def test_needs_check_ignores_summed_flag() -> None:
    """Флаг ``summed`` сам по себе не отправляет позицию на проверку."""
    position = Position(name="Кабель", quantity=1, flags=["summed"])

    assert needs_check(position) is False


def test_check_reasons_reports_units_differ_flag() -> None:
    """Флаг разных единиц получает русское пояснение."""
    position = Position(name="Кабель", quantity=1, flags=["units_differ"])

    assert check_reasons(position) == ["в документах разные единицы"]


def test_check_reasons_reports_qty_conflict() -> None:
    """Расхождение количеств попадает в причины проверки."""
    position = Position(name="Кабель", quantity=1, qty_conflict=True)

    assert check_reasons(position) == ["количества в документах расходятся"]


def test_check_reasons_reports_missing_quantity() -> None:
    """Отсутствие количества попадает в причины проверки."""
    position = Position(name="Кабель")

    assert check_reasons(position) == ["количество не указано"]


def test_export_result_xlsx_check_sheet_uses_needs_check(tmp_path: Path) -> None:
    """Лист «Проверка» содержит только позиции, для которых needs_check истинно."""
    positions = [
        Position(name="Кабель", confidence=0.59),
        Position(name="Автомат", confidence=0.9, quantity=2),
        Position(name="Гильза", quantity=3, flags=["summed"]),
        Position(name="Труба", quantity=4, flags=["units_differ"]),
    ]
    path = tmp_path / "result.xlsx"

    export_result_xlsx(positions, [], [], [], [], [], path)

    book = openpyxl.load_workbook(path)
    try:
        sheet = book[SHEET_CHECK]
        actual = [
            sheet.cell(row=row, column=1).value
            for row in range(2, sheet.max_row + 1)
            if sheet.cell(row=row, column=1).value is not None
        ]
    finally:
        book.close()

    expected = [position.name for position in positions if needs_check(position)]
    assert actual == expected
