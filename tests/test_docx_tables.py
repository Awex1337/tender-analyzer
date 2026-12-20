"""Тесты разбора таблиц Word-документа пакета тендера."""

from __future__ import annotations

from pathlib import Path

import pytest
from docx import Document

from tender.extract.docx_tables import extract
from tender.ingest.inventory import DocumentRecord
from tender.normalize import norm_unit
from tender.schema import Category


def make_doc(rel_path: str) -> DocumentRecord:
    """Запись описи документа с заполненными обязательными полями."""
    return DocumentRecord(
        path=rel_path,
        ext=".docx",
        size=0,
        sha256="0" * 64,
    )


def _write_doc(path: Path, build) -> Path:
    """Документ, собранный функцией ``build`` на объекте :class:`Document`."""
    document = Document()
    build(document)
    document.save(path)
    return path


def _table(document: Document, rows: list[tuple[str, ...]]) -> None:
    """Таблица с указанными строками."""
    table = document.add_table(rows=len(rows), cols=len(rows[0]))
    for row_index, row in enumerate(rows):
        for col_index, value in enumerate(row):
            table.cell(row_index, col_index).text = value


def _positional_rows() -> list[tuple[str, ...]]:
    """Позиционная таблица с группами «Оборудование» и «Материалы»."""
    return [
        ("№", "Наименование", "Ед. изм.", "Кол-во", "Примечание"),
        ("1", "2", "3", "4", "5"),
        ("Оборудование", "Оборудование", "Оборудование", "Оборудование", "Оборудование"),
        ("1", "Шкаф ШЭ", "шт", "2", "или аналог"),
        ("2", "Клемма WDU 2,5", "шт", "118 шт. на стеллажах", ""),
        ("Материалы", "Материалы", "Материалы", "Материалы", "Материалы"),
        ("1", "Кабель ВВГнг 3х2,5", "м", "123", ""),
    ]


def test_positional_table_groups_and_categories(tmp_path: Path) -> None:
    """Группы и категории берутся из строк-групп; источник содержит таблицу и строку."""
    path = _write_doc(
        tmp_path / "spec.docx",
        lambda document: _table(document, _positional_rows()),
    )

    result = extract(make_doc("files/spec.docx"), path)

    assert [position.name for position in result.positions] == [
        "Шкаф ШЭ",
        "Клемма WDU 2,5",
        "Кабель ВВГнг 3х2,5",
    ]
    assert [position.category for position in result.positions] == [
        Category.EQUIPMENT,
        Category.EQUIPMENT,
        Category.MATERIAL,
    ]
    assert [position.group for position in result.positions] == [
        "Оборудование",
        "Оборудование",
        "Материалы",
    ]
    assert result.positions[0].quantity == 2
    assert result.positions[0].unit == "шт"
    # Примечание «или аналог» сохраняется как есть.
    assert result.positions[0].note == "или аналог"
    source = result.positions[0].sources[0]
    assert source.table == 1
    assert source.row == 4
    assert source.file == "files/spec.docx"
    assert result.positions[0].confidence == 0.85


def test_quantity_with_unit_and_note(tmp_path: Path) -> None:
    """«118 шт. на стеллажах» даёт количество, единицу и остаток в примечании."""
    path = _write_doc(
        tmp_path / "spec.docx",
        lambda document: _table(document, _positional_rows()),
    )

    result = extract(make_doc("files/spec.docx"), path)

    position = result.positions[1]
    assert position.quantity == 118
    assert position.unit == norm_unit("шт")
    assert position.note is not None
    assert "на стеллажах" in position.note


def test_name_of_digits_is_skipped(tmp_path: Path) -> None:
    """Строка с наименованием из одних цифр позицией не является."""
    path = _write_doc(
        tmp_path / "spec.docx",
        lambda document: _table(
            document,
            [
                ("№", "Наименование", "Ед. изм.", "Кол-во"),
                ("1", "123", "шт", "5"),
                ("2", "Шкаф ШЭ", "шт", "2"),
            ],
        ),
    )

    result = extract(make_doc("files/spec.docx"), path)

    assert [position.name for position in result.positions] == ["Шкаф ШЭ"]


def test_requirement_table_adds_characteristics(tmp_path: Path) -> None:
    """Таблица требований дописывает характеристики позиции из таблицы выше."""

    def build(document: Document) -> None:
        _table(document, _positional_rows())
        document.add_paragraph("Требования к шкафу ШЭ")
        _table(
            document,
            [
                ("Наименование параметра", "Требуемое значение", "Предложение участника"),
                ("Степень защиты", "IP54", ""),
                ("Рабочее напряжение", "230 В", ""),
            ],
        )

    path = _write_doc(tmp_path / "spec.docx", build)

    result = extract(make_doc("files/spec.docx"), path)

    # Новая позиция из таблицы требований не появляется.
    assert [position.name for position in result.positions] == [
        "Шкаф ШЭ",
        "Клемма WDU 2,5",
        "Кабель ВВГнг 3х2,5",
    ]
    characteristics = result.positions[0].characteristics
    assert characteristics is not None
    assert "Степень защиты: IP54" in characteristics
    assert "Рабочее напряжение: 230 В" in characteristics


def test_signal_table_is_skipped(tmp_path: Path) -> None:
    """Таблица без колонки количества пропускается."""
    path = _write_doc(
        tmp_path / "spec.docx",
        lambda document: _table(
            document,
            [
                ("Наименование сигнала", "Тип сигнала"),
                ("Авария «Пожар»", "Дискретный"),
                ("Пуск вентилятора", "Цифровой"),
            ],
        ),
    )

    result = extract(make_doc("files/spec.docx"), path)

    assert result.positions == []


def test_mounted_quantity_column_is_not_characteristics(tmp_path: Path) -> None:
    """«Количество монтируемого оборудования» — это количество, а не характеристики."""
    path = _write_doc(
        tmp_path / "spec.docx",
        lambda document: _table(
            document,
            [
                (
                    "№",
                    "Наименование оборудования",
                    "Количество монтируемого оборудования",
                    "Основные параметры",
                ),
                ("1", "Шкаф ШЭ", "2 шт", "IP54"),
            ],
        ),
    )

    result = extract(make_doc("files/spec.docx"), path)

    assert len(result.positions) == 1
    position = result.positions[0]
    assert position.name == "Шкаф ШЭ"
    assert position.quantity == 2
    assert position.unit == "шт"
    assert position.mark == "IP54"
    assert position.characteristics is None


def test_demolition_table_note(tmp_path: Path) -> None:
    """Демонтируемый тип уходит в примечание, наименование берётся из устанавливаемого."""
    path = _write_doc(
        tmp_path / "spec.docx",
        lambda document: _table(
            document,
            [
                (
                    "№",
                    "Тип демонтируемого оборудования",
                    "Тип устанавливаемого оборудования",
                    "Количество монтируемого оборудования",
                ),
                ("1", "Шкаф ШЭ-1", "Шкаф ШЭ-2", "2 шт"),
            ],
        ),
    )

    result = extract(make_doc("files/spec.docx"), path)

    assert len(result.positions) == 1
    position = result.positions[0]
    assert position.name == "Шкаф ШЭ-2"
    assert position.quantity == 2
    assert position.unit == "шт"
    assert position.note is not None
    assert "демонтируемое: Шкаф ШЭ-1" in position.note
    assert position.sources[0].row == 2


@pytest.mark.parametrize(
    "unit_header",
    ["Ед. изм.", "Ед.изм.", "ед изм", "Единица измерения", "ЕДИН. ИЗМ."],
)
def test_unit_header_spellings(unit_header: str, tmp_path: Path) -> None:
    """Любое написание заголовка единиц измерения даёт каноническую единицу."""
    path = _write_doc(
        tmp_path / "spec.docx",
        lambda document: _table(
            document,
            [
                ("№", "Наименование", unit_header, "Кол-во"),
                ("1", "Шкаф ШЭ", "шт", "2"),
            ],
        ),
    )

    result = extract(make_doc("files/spec.docx"), path)

    assert len(result.positions) == 1
    assert result.positions[0].unit == norm_unit("шт")


@pytest.mark.parametrize("qty_header", ["Кол-во", "Количество", "Кол.", "Кол-во,"])
def test_qty_header_spellings(qty_header: str, tmp_path: Path) -> None:
    """Любое написание заголовка количества даёт количество позиции."""
    path = _write_doc(
        tmp_path / "spec.docx",
        lambda document: _table(
            document,
            [
                ("№", "Наименование", "Ед. изм.", qty_header),
                ("1", "Шкаф ШЭ", "шт", "2"),
            ],
        ),
    )

    result = extract(make_doc("files/spec.docx"), path)

    assert len(result.positions) == 1
    assert result.positions[0].quantity == 2


@pytest.mark.parametrize("mark_header", ["Марка", "Обозначение", "Тип"])
def test_mark_column_goes_to_mark(mark_header: str, tmp_path: Path) -> None:
    """Колонка марки заполняет ``Position.mark`` и не становится наименованием."""
    path = _write_doc(
        tmp_path / "spec.docx",
        lambda document: _table(
            document,
            [
                ("№", "Наименование", mark_header, "Ед. изм.", "Кол-во"),
                ("1", "Шкаф распределительный", "ШЭ-220", "шт", "2"),
            ],
        ),
    )

    result = extract(make_doc("files/spec.docx"), path)

    assert len(result.positions) == 1
    position = result.positions[0]
    assert position.name == "Шкаф распределительный"
    assert position.mark == "ШЭ-220"
    assert position.quantity == 2


def test_name_header_wins_over_mark(tmp_path: Path) -> None:
    """«Наименование, рекомендуемая марка» — колонка наименования, а не марки."""
    path = _write_doc(
        tmp_path / "spec.docx",
        lambda document: _table(
            document,
            [
                ("№", "Наименование, рекомендуемая марка", "Ед. изм.", "Кол-во"),
                ("1", "Кабель ВВГнг 3х2,5", "м", "120"),
            ],
        ),
    )

    result = extract(make_doc("files/spec.docx"), path)

    assert len(result.positions) == 1
    position = result.positions[0]
    assert position.name == "Кабель ВВГнг 3х2,5"
    assert position.mark is None


def test_params_designation_goes_to_mark(tmp_path: Path) -> None:
    """Короткое обозначение в колонке параметров уходит в марку и не дублируется."""
    path = _write_doc(
        tmp_path / "spec.docx",
        lambda document: _table(
            document,
            [
                ("№", "Наименование", "Основные параметры", "Ед. изм.", "Кол-во"),
                ("1", "Шкаф распределительный", "ШО-220/II УХЛ1", "шт", "2"),
            ],
        ),
    )

    result = extract(make_doc("files/spec.docx"), path)

    assert len(result.positions) == 1
    position = result.positions[0]
    assert position.mark == "ШО-220/II УХЛ1"
    assert position.characteristics is None


def test_params_with_comma_stays_characteristics(tmp_path: Path) -> None:
    """Значение с запятой обозначением не является и остаётся характеристикой."""
    path = _write_doc(
        tmp_path / "spec.docx",
        lambda document: _table(
            document,
            [
                ("№", "Наименование", "Техническая характеристика", "Ед. изм.", "Кол-во"),
                ("1", "Выключатель автоматический", "0,4 кВ, до 630 А", "шт", "4"),
            ],
        ),
    )

    result = extract(make_doc("files/spec.docx"), path)

    assert len(result.positions) == 1
    position = result.positions[0]
    assert position.mark is None
    assert position.characteristics == "0,4 кВ, до 630 А"


def test_mark_column_wins_over_params_column(tmp_path: Path) -> None:
    """При наличии колонки марки параметры остаются характеристиками."""
    path = _write_doc(
        tmp_path / "spec.docx",
        lambda document: _table(
            document,
            [
                ("№", "Наименование", "Марка", "Техническая характеристика", "Кол-во"),
                ("1", "Шкаф распределительный", "ШЭ-220", "0,4 кВ, до 630 А", "2"),
            ],
        ),
    )

    result = extract(make_doc("files/spec.docx"), path)

    assert len(result.positions) == 1
    position = result.positions[0]
    assert position.mark == "ШЭ-220"
    assert position.characteristics == "0,4 кВ, до 630 А"


def test_merged_header_cells_give_one_role(tmp_path: Path) -> None:
    """Склеенная ячейка заголовка даёт роль только первой из одинаковых колонок."""
    path = _write_doc(
        tmp_path / "spec.docx",
        lambda document: _table(
            document,
            [
                ("№", "Наименование", "Ед. изм.", "Ед. изм.", "Кол-во"),
                ("1", "Шкаф ШЭ", "шт", "шт", "2"),
            ],
        ),
    )

    result = extract(make_doc("files/spec.docx"), path)

    assert len(result.positions) == 1
    position = result.positions[0]
    assert position.name == "Шкаф ШЭ"
    assert position.unit == norm_unit("шт")
    assert position.quantity == 2
