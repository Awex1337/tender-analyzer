"""Проверка приведения написаний единиц измерения к каноническим формам."""

from __future__ import annotations

import pytest

from tender.extract.vor_formula import fix_unit


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("м.кв", "м2"),
        ("м кв.", "м2"),
        ("кв. м", "м2"),
        ("м.куб.", "м3"),
        ("куб.м", "м3"),
        ("пог. м", "м"),
        ("м²", "м2"),
    ],
)
def test_fix_unit_maps_area_and_length_spellings(raw: str, expected: str) -> None:
    assert fix_unit(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("шт", "шт"),
        ("компл", "компл"),
    ],
)
def test_fix_unit_keeps_plain_units(raw: str, expected: str) -> None:
    assert fix_unit(raw) == expected
