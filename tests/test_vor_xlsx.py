"""Тесты разбора ведомости объёмов работ из книги Excel."""

from __future__ import annotations

from pathlib import Path

import openpyxl
import pytest

from tender.extract.vor_xlsx import extract
from tender.ingest.inventory import DocumentRecord

# Строка заголовков ВОР.
HEADER = (
    "№ пп",
    "Наименование работ",
    "Ед. изм.",
    "Кол-во (объем работ)",
    "Ссылка на чертежи",
    "Формула расчета объемов работ и расхода материалов",
    "Примечание",
)

SECTION = "Раздел 1. Монтажные работы"


def make_doc(rel_path: str) -> DocumentRecord:
    """Запись описи документа с заполненными обязательными полями."""
    return DocumentRecord(
        path=rel_path,
        ext=".xlsx",
        size=0,
        sha256="0" * 64,
    )


def _write_book(
    path: Path,
    sheets: dict[str, list[tuple[object, ...]]],
    no_header: set[str] = frozenset(),
) -> Path:
    """Книга с указанными листами; заголовок не пишется только на листы из ``no_header``.

    Строки листа получаются такие: 1 — шапка «Ведомость объемов работ № 1»,
    2 — строка заголовков, 3 — нумерация колонок, далее строки ``rows``.
    """
    workbook = openpyxl.Workbook()
    workbook.remove(workbook.active)
    for title, rows in sheets.items():
        sheet = workbook.create_sheet(title)
        sheet.append(("Ведомость объемов работ № 1",))
        if title not in no_header:
            sheet.append(HEADER)
            sheet.append(tuple(range(1, len(HEADER) + 1)))
        for row in rows:
            sheet.append(row)
    workbook.save(path)
    return path


def _work_rows(formula: str) -> list[tuple[object, ...]]:
    """Раздел и одна работа с указанной формулой расчёта."""
    return [
        (SECTION,),
        (1, "Установка клемм", "100 шт", 4.55, "", formula, ""),
    ]


def test_positions_from_all_sheets(tmp_path: Path) -> None:
    """Позиции находятся на каждом листе: группа, раздел, количество и источник."""
    path = _write_book(
        tmp_path / "vor.xlsx",
        {
            "ОПУ": _work_rows("Клемма проходная WDU 2,5 - 455 шт."),
            "ОРУ": _work_rows("Клемма проходная WDU 2,5 - 455 шт."),
            "КЛ": _work_rows("Клемма проходная WDU 2,5 - 455 шт."),
        },
    )

    result = extract(make_doc("files/vor.xlsx"), path)

    assert result.warnings == []
    assert len(result.positions) == 3
    assert [position.group for position in result.positions] == ["ОПУ", "ОРУ", "КЛ"]
    for position in result.positions:
        assert position.section == SECTION
        assert position.quantity == 455
        assert position.confidence == 0.9
        assert position.sources[0].sheet == position.group
        # Шапка на строке 1, заголовок на 2, нумерация на 3, раздел на 4, работа на 5.
        assert position.sources[0].row == 5
    assert result.positions[0].name == "Клемма проходная WDU 2,5"
    assert result.positions[0].unit == "шт"


def test_sheet_without_header_is_skipped(tmp_path: Path) -> None:
    """Лист без строки заголовков пропускается с предупреждением."""
    path = _write_book(
        tmp_path / "vor.xlsx",
        {
            "ОПУ": _work_rows("Клемма проходная WDU 2,5 - 455 шт."),
            "Пусто": [("Здесь нет ни заголовка, ни работ",)],
        },
        no_header={"Пусто"},
    )

    result = extract(make_doc("files/vor.xlsx"), path)

    assert "лист «Пусто»: не найдена строка заголовков ВОР" in result.warnings
    assert [position.group for position in result.positions] == ["ОПУ"]


def test_work_without_formula_gives_no_position(tmp_path: Path) -> None:
    """Работа с пустой формулой остаётся только в ``works``."""
    path = _write_book(
        tmp_path / "vor.xlsx",
        {"ОПУ": _work_rows("")},
    )

    result = extract(make_doc("files/vor.xlsx"), path)

    assert result.positions == []
    assert result.hard_cells == []
    assert len(result.works) == 1
    assert result.works[0].name == "Установка клемм"
    # Множитель единицы остаётся: 4,55 здесь — это сотни.
    assert result.works[0].unit == "100 шт"
    assert result.works[0].quantity == 4.55
    assert result.works[0].sheet == "ОПУ"
    assert result.works[0].section == SECTION
    # Шапка на строке 1, заголовок на 2, нумерация на 3, раздел на 4, работа на 5.
    assert result.works[0].row == 5


def test_unparsable_formula_becomes_hard_cell(tmp_path: Path) -> None:
    """Формула без количества и единицы уходит в «трудные» ячейки."""
    path = _write_book(
        tmp_path / "vor.xlsx",
        {"ОПУ": _work_rows("Материалы по месту")},
    )

    result = extract(make_doc("files/vor.xlsx"), path)

    assert result.positions == []
    assert len(result.hard_cells) == 1
    hard = result.hard_cells[0]
    # Шапка на строке 1, заголовок на 2, нумерация на 3, раздел на 4, работа на 5.
    assert hard.cell_id == "ОПУ!R5"
    assert hard.text == "Материалы по месту"
    assert hard.work_name == "Установка клемм"
    assert hard.section == SECTION
    assert hard.row == 5


def test_source_ref_table_field() -> None:
    """``SourceRef`` хранит номер таблицы внутри документа."""
    from tender.schema import SourceRef

    assert SourceRef(file="a", table=2).table == 2


@pytest.mark.parametrize("ext", [".xlsx", ".xlsm"])
def test_xlsm_is_read_too(tmp_path: Path, ext: str) -> None:
    """Книга ``.xlsm`` разбирается так же, как ``.xlsx``."""
    path = _write_book(
        tmp_path / f"vor{ext}",
        {"ОПУ": _work_rows("Клемма проходная WDU 2,5 - 455 шт.")},
    )

    result = extract(make_doc(f"files/vor{ext}"), path)

    assert len(result.positions) == 1
    assert result.positions[0].quantity == 455
