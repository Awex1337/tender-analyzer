"""Одно количество в двух единицах: «м / кг», «120 / 95,5» (придуманные строки)."""

from __future__ import annotations

import pytest

from tender.extract.pdf_spec import _paired_quantity


@pytest.mark.parametrize(
    ("qty", "unit", "expected"),
    [
        ("120 / 95,5", "м / кг", [(120.0, "м"), (95.5, "кг")]),
        ("7 / 0,3", "шт. / кг", [(7.0, "шт"), (0.3, "кг")]),
        # Площадь покрытия — не единица закупки.
        ("9 / 2,5", "м 2 / кг", [(2.5, "кг"), (9.0, "м2")]),
        # Чисел и единиц не поровну или единица неизвестна — пар нет.
        ("120", "м / кг", []),
        ("120 / 95,5", "м", []),
        ("1 / 2 / 3", "м / кг", []),
        ("4 / 8", "шт / поз", []),
        ("12", "шт", []),
    ],
)
def test_paired_quantity(qty: str, unit: str, expected: list[tuple[float, str]]) -> None:
    assert _paired_quantity(qty, unit) == expected
