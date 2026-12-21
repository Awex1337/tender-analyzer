"""Строки таблицы Word без наименования: имя из подзаголовка, обозначение в марку."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from docx import Document

from tender.extract.docx_tables import extract
from tender.ingest.inventory import DocumentRecord

# Колонки таблиц в этих тестах: №, наименование, характеристика, количество, единица.
_HEADER = ("№", "Наименование", "Техническая характеристика", "Кол-во", "Ед. изм.")


def make_doc(rel_path: str = "TECH/1.docx") -> DocumentRecord:
    """Запись описи документа: путь используется только как ссылка в ``SourceRef``."""
    return DocumentRecord(path=rel_path, ext=".docx", size=0, sha256="0" * 64)


def make_table(rows: list[tuple[str, ...]], rel_path: str = "TECH/1.docx") -> Any:
    """``.docx`` с одной таблицей: первая строка — заголовок, остальные — данные."""
    document = Document()
    table = document.add_table(rows=len(rows), cols=len(_HEADER))
    for row_index, cells in enumerate(rows):
        for column, value in enumerate(cells):
            table.rows[row_index].cells[column].text = value
    path = Path(rel_path)
    document.save(path)
    return extract(make_doc(rel_path), path)


def test_empty_name_takes_sub_heading_and_keeps_designation(tmp_path: Path) -> None:
    """Подзаголовок даёт имя строкам без наименования, обозначение остаётся маркой."""
    rel = str(tmp_path / "sub_heading.docx")
    result = make_table(
        [
            _HEADER,
            ("", "Кабель контрольный с медными жилами", "", "", ""),
            ("1", "", "КВВГнг 4х1,5", "100", "м"),
            ("2", "", "КВВГнг 5х2,5", "50", "м"),
        ],
        rel,
    )

    assert len(result.positions) == 2
    assert [position.name for position in result.positions] == [
        "Кабель контрольный с медными жилами"
    ] * 2
    assert [position.mark for position in result.positions] == [
        "КВВГнг 4х1,5",
        "КВВГнг 5х2,5",
    ]
    assert [position.quantity for position in result.positions] == [100.0, 50.0]
    assert [position.unit for position in result.positions] == ["м", "м"]


def test_empty_name_without_sub_heading_uses_designation(tmp_path: Path) -> None:
    """Без подзаголовка именем строки становится её обозначение."""
    rel = str(tmp_path / "no_heading.docx")
    result = make_table(
        [
            _HEADER,
            ("1", "", "КВВГнг 4х1,5", "100", "м"),
            ("2", "", "КВВГнг 5х2,5", "50", "м"),
        ],
        rel,
    )

    assert [position.name for position in result.positions] == [
        "КВВГнг 4х1,5",
        "КВВГнг 5х2,5",
    ]
    assert [position.mark for position in result.positions] == [
        "КВВГнг 4х1,5",
        "КВВГнг 5х2,5",
    ]


def test_category_group_row_is_not_used_as_name_group(tmp_path: Path) -> None:
    """Строка «2. | Материалы» задаёт категорию и именем строки без наименования не становится."""
    rel = str(tmp_path / "materials.docx")
    result = make_table(
        [
            _HEADER,
            ("2.", "Материалы", "", "", ""),
            ("3", "", "КВВГнг 4х1,5", "100", "м"),
        ],
        rel,
    )

    assert len(result.positions) == 1
    assert result.positions[0].name == "КВВГнг 4х1,5"
    assert result.positions[0].mark == "КВВГнг 4х1,5"


def test_empty_name_and_empty_quantity_is_skipped(tmp_path: Path) -> None:
    """Строка без наименования и без количества позицией не является."""
    rel = str(tmp_path / "empty_row.docx")
    result = make_table(
        [
            _HEADER,
            ("", "Кабель контрольный с медными жилами", "", "", ""),
            ("1", "", "", "", ""),
            ("2", "", "КВВГнг 4х1,5", "100", "м"),
        ],
        rel,
    )

    assert len(result.positions) == 1
    assert result.positions[0].name == "Кабель контрольный с медными жилами"
    assert result.positions[0].quantity == 100.0


def test_empty_name_and_empty_quantity_with_designation_is_skipped(tmp_path: Path) -> None:
    """Строка без наименования и без количества позицией не является, даже с обозначением."""
    rel = str(tmp_path / "empty_qty.docx")
    result = make_table(
        [
            _HEADER,
            ("", "Кабель контрольный с медными жилами", "", "", ""),
            ("1", "", "КВВГнг 4х1,5", "", "м"),
        ],
        rel,
    )

    assert result.positions == []


def test_decimal_comma_in_designation_is_a_mark(tmp_path: Path) -> None:
    """Запятая между цифрами — десятичная: обозначение уходит в марку."""
    rel = str(tmp_path / "decimal_comma.docx")
    result = make_table(
        [
            _HEADER,
            ("1", "Клемма", "АБВ 2,5", "10", "шт"),
        ],
        rel,
    )

    assert len(result.positions) == 1
    assert result.positions[0].name == "Клемма"
    assert result.positions[0].mark == "АБВ 2,5"
