"""Какой лист делает книгу книгой сметчика."""

from __future__ import annotations

from pathlib import Path

import pytest
from record_helpers import make_book

from tender.gold import load_gold, mat_sheets
from tender.ingest.textinfo import is_answer_book


def test_mat_sheets() -> None:
    """«Мат» с номером или пометкой подходит, «Материалы» — нет."""
    suitable = ["Мат", "мат ", " МАТ", "Мат (2)", "Мат.", "Мат 1", "Мат_изм"]
    assert mat_sheets([*suitable, "Материалы", "материал", "Формат", "Лист1"]) == suitable


@pytest.mark.parametrize(
    ("sheets", "chosen"),
    [(("Лист1", "Мат (2)"), "Мат (2)"), (("Мат (2)", "Мат"), "Мат")],
)
def test_load_gold_chooses_sheet(tmp_path: Path, sheets: tuple[str, ...], chosen: str) -> None:
    """Точный «Мат» важнее похожего, в источнике — настоящее имя листа."""
    positions = load_gold(make_book(tmp_path / "a.xlsx", sheets), "t").positions
    assert len(positions) == 1
    assert positions[0].sources[0].sheet == chosen


def test_several_similar_sheets(tmp_path: Path) -> None:
    """Из нескольких похожих листов программа не выбирает сама."""
    book = make_book(tmp_path / "c.xlsx", ("Мат 1", "Мат 2"))
    with pytest.raises(ValueError) as error:
        load_gold(book, "t")
    assert str(error.value) == (
        "В книге c.xlsx несколько листов «Мат»: Мат 1, Мат 2. "
        "Оставьте один или назовите нужный «Мат»"
    )
    assert is_answer_book(book)


def test_materials_sheet_is_a_document(tmp_path: Path) -> None:
    """Ведомость с листом «Материалы» — обычный документ."""
    book = make_book(tmp_path / "d.xlsx", ("Материалы",))
    assert not is_answer_book(book)
    with pytest.raises(ValueError, match="Лист «Мат» не найден в книге d.xlsx"):
        load_gold(book, "t")
