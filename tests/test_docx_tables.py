"""Тесты разбора таблиц Word-документа пакета тендера."""

from __future__ import annotations

from pathlib import Path

import pytest
from docx import Document

from tender.assemble.cleanup import clean_positions
from tender.extract.docx_tables import extract
from tender.ingest.inventory import DocumentRecord
from tender.normalize import norm_unit
from tender.schema import Category


def _multi_cell(*lines: str) -> str:
    """Ячейка с несколькими строками текста."""
    return "\n".join(lines)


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


def test_requirement_column_numbers_are_not_characteristics(tmp_path: Path) -> None:
    """Номера граф под шапкой таблицы требований в характеристики не идут."""

    def build(document: Document) -> None:
        _table(document, _positional_rows())
        document.add_paragraph("Требования к шкафу ШЭ")
        _table(
            document,
            [
                ("Наименование параметра", "Требуемое значение", "Предложение участника"),
                ("1", "2", "3"),
                ("Степень защиты", "IP54", ""),
                ("Число вводов", "2", ""),
            ],
        )

    path = _write_doc(tmp_path / "spec.docx", build)

    result = extract(make_doc("files/spec.docx"), path)

    assert result.positions[0].characteristics == "Степень защиты: IP54\nЧисло вводов: 2"


def test_required_products_without_quantity(tmp_path: Path) -> None:
    """Изделия таблицы требований без количества читаются с пометкой, параметры не теряют изделие."""
    path = _write_doc(
        tmp_path / "spec.docx",
        lambda document: _table(
            document,
            [
                ("№ п/п", "Наименование продукции", "Наименование параметра", "Требуемое значение"),
                ("1", "2", "3", "4"),
                ("1", "Насос НЦ-5", "Напор, м", "30"),
                ("1", "Насос НЦ-5", "Подача, м3/ч", "5"),
                ("2", "Бак", "Объём, л", "200"),
            ],
        ),
    )

    result = extract(make_doc("files/spec.docx"), path)

    assert [(p.name, p.quantity) for p in result.positions] == [("Насос НЦ-5", None), ("Бак", None)]
    kept, rejected = clean_positions(result.positions)
    assert not kept
    assert {item.reason for item in rejected} == {"таблица требований без количества"}


def test_products_with_parameters_and_quantity(tmp_path: Path) -> None:
    """Если в такой таблице есть количество, это обычная спецификация."""
    path = _write_doc(
        tmp_path / "spec.docx",
        lambda document: _table(
            document,
            [
                ("Наименование", "Наименование параметра", "Требуемое значение", "Ед. изм.", "Кол-во"),
                ("Насос НЦ-5", "Напор, м", "30", "шт", "2"),
                ("Насос НЦ-5", "Подача, м3/ч", "5", "шт", "2"),
                ("Бак", "Объём, л", "200", "шт", "1"),
            ],
        ),
    )

    result = extract(make_doc("files/spec.docx"), path)

    assert [(p.name, p.quantity, p.unit, p.flags) for p in result.positions] == [
        ("Насос НЦ-5", 2, "шт", []),
        ("Бак", 1, "шт", []),
    ]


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


def test_multi_line_quantity_with_matching_names(tmp_path: Path) -> None:
    """Строки количеств сопоставляются со строками наименований построчно."""
    path = _write_doc(
        tmp_path / "spec.docx",
        lambda document: _table(
            document,
            [
                ("№", "Наименование", "Ед. изм.", "Кол-во"),
                (
                    "1",
                    _multi_cell("Кабель ВВГнг 3х2,5", "Кабель ВВГнг 4х2,5"),
                    "м",
                    _multi_cell("120", "80"),
                ),
            ],
        ),
    )

    result = extract(make_doc("files/spec.docx"), path)

    assert [(position.name, position.quantity) for position in result.positions] == [
        ("Кабель ВВГнг 3х2,5", 120),
        ("Кабель ВВГнг 4х2,5", 80),
    ]
    assert [position.unit for position in result.positions] == ["м", "м"]
    assert result.warnings == []


def test_multi_line_quantity_with_common_prefix(tmp_path: Path) -> None:
    """Строк наименований на одну больше: первая общая и оканчивается на двоеточие."""
    path = _write_doc(
        tmp_path / "spec.docx",
        lambda document: _table(
            document,
            [
                ("№", "Наименование", "Ед. изм.", "Кол-во"),
                (
                    "1",
                    _multi_cell(
                        "Кабель силовой:",
                        "- ВВГнг 3х2,5",
                        "- ВВГнг 4х2,5",
                    ),
                    "м",
                    _multi_cell("120", "80"),
                ),
            ],
        ),
    )

    result = extract(make_doc("files/spec.docx"), path)

    assert [(position.name, position.quantity) for position in result.positions] == [
        ("Кабель силовой ВВГнг 3х2,5", 120),
        ("Кабель силовой ВВГнг 4х2,5", 80),
    ]


def test_multi_line_quantity_per_line_unit(tmp_path: Path) -> None:
    """Единица измерения берётся из соответствующей строки колонки единиц."""
    path = _write_doc(
        tmp_path / "spec.docx",
        lambda document: _table(
            document,
            [
                ("№", "Наименование", "Ед. изм.", "Кол-во"),
                (
                    "1",
                    _multi_cell("Кабель ВВГнг 3х2,5", "Светильник СП 51"),
                    _multi_cell("м", "шт"),
                    _multi_cell("120", "8"),
                ),
            ],
        ),
    )

    result = extract(make_doc("files/spec.docx"), path)

    assert [(position.unit, position.quantity) for position in result.positions] == [
        ("м", 120),
        ("шт", 8),
    ]


def test_multi_line_quantity_mismatch_gives_one_position(tmp_path: Path) -> None:
    """Количеств больше, чем наименований: позиция одна, количество неизвестно."""
    path = _write_doc(
        tmp_path / "spec.docx",
        lambda document: _table(
            document,
            [
                ("№", "Наименование", "Ед. изм.", "Кол-во"),
                (
                    "1",
                    "Кабель ВВГнг 3х2,5",
                    "м",
                    _multi_cell("120", "80", "40"),
                ),
            ],
        ),
    )

    result = extract(make_doc("files/spec.docx"), path)

    assert len(result.positions) == 1
    position = result.positions[0]
    assert position.name == "Кабель ВВГнг 3х2,5"
    assert position.quantity is None
    assert position.confidence == 0.5
    assert position.note is not None
    assert "120" in position.note
    assert "80" in position.note
    assert result.warnings == [
        "таблица 1, строка 2: несколько количеств, не удалось сопоставить с наименованиями"
    ]


def test_numbers_on_different_lines_are_not_glued(tmp_path: Path) -> None:
    """Перенос строки внутри ячейки не склеивает числа в одно количество."""
    path = _write_doc(
        tmp_path / "spec.docx",
        lambda document: _table(
            document,
            [
                ("№", "Наименование", "Ед. изм.", "Кол-во"),
                ("1", "Клемма WDU 2,5", "шт", _multi_cell("118", "на стеллажах")),
            ],
        ),
    )

    result = extract(make_doc("files/spec.docx"), path)

    assert len(result.positions) == 1
    position = result.positions[0]
    assert position.quantity == 118
    assert position.unit == norm_unit("шт")


def test_work_row_goes_to_works(tmp_path: Path) -> None:
    """Строка «Монтаж кабеля…» — работа, а не позиция."""
    path = _write_doc(
        tmp_path / "spec.docx",
        lambda document: _table(
            document,
            [
                ("№", "Наименование", "Ед. изм.", "Кол-во"),
                ("1", "Монтаж кабеля ВВГнг 3х2,5", "м", "120"),
                ("2", "Шкаф ШЭ", "шт", "2"),
            ],
        ),
    )

    result = extract(make_doc("files/spec.docx"), path)

    assert [position.name for position in result.positions] == ["Шкаф ШЭ"]
    assert [work.name for work in result.works] == ["Монтаж кабеля ВВГнг 3х2,5"]
    assert result.works[0].quantity == 120
    assert result.works[0].unit == "м"
    assert result.works[0].file == "files/spec.docx"
    assert result.works[0].row == 2


def test_device_and_installation_names_stay_positions(tmp_path: Path) -> None:
    """«Устройство» и «Установка» в наименовании не делают строку работой."""
    path = _write_doc(
        tmp_path / "spec.docx",
        lambda document: _table(
            document,
            [
                ("№", "Наименование", "Ед. изм.", "Кол-во"),
                ("1", "Устройство комплектное переносное", "шт", "2"),
                ("2", "Установка пожаротушения", "компл", "1"),
            ],
        ),
    )

    result = extract(make_doc("files/spec.docx"), path)

    assert [position.name for position in result.positions] == [
        "Устройство комплектное переносное",
        "Установка пожаротушения",
    ]
    assert result.works == []


def test_machines_table_goes_to_machines(tmp_path: Path) -> None:
    """Таблица машин и механизмов не даёт позиций."""
    path = _write_doc(
        tmp_path / "spec.docx",
        lambda document: _table(
            document,
            [
                (
                    "№",
                    "Наименование",
                    "Марка",
                    "Количество",
                    "Область применения",
                ),
                ("1", "Автокран", "Кр-6411", "2", "Подъём тяжёлых конструкций"),
                ("2", "Бетономешалка", "", "1", "Приготовление раствора"),
            ],
        ),
    )

    result = extract(make_doc("files/spec.docx"), path)

    assert result.positions == []
    assert [(machine.name, machine.quantity) for machine in result.machines] == [
        ("Автокран", 2),
        ("Бетономешалка", 1),
    ]
    assert result.machines[0].mark == "Кр-6411"
    assert result.machines[0].purpose == "Подъём тяжёлых конструкций"
    assert result.machines[0].file == "files/spec.docx"
    assert result.machines[0].table == 1
    assert result.machines[0].row == 2


def test_machines_table_with_purpose_column(tmp_path: Path) -> None:
    """Колонка «Назначение» тоже помечает таблицу как таблицу машин."""
    path = _write_doc(
        tmp_path / "spec.docx",
        lambda document: _table(
            document,
            [
                ("№", "Наименование", "Кол-во", "Назначение"),
                ("1", "Бульдозер", "1", "Разработка грунта"),
            ],
        ),
    )

    result = extract(make_doc("files/spec.docx"), path)

    assert result.positions == []
    assert len(result.machines) == 1
    assert result.machines[0].name == "Бульдозер"
    assert result.machines[0].purpose == "Разработка грунта"


def test_machines_table_with_unit_column_is_positional(tmp_path: Path) -> None:
    """Колонка единиц измерения делает таблицу позиционной, а не таблицей машин."""
    path = _write_doc(
        tmp_path / "spec.docx",
        lambda document: _table(
            document,
            [
                ("№", "Наименование", "Ед. изм.", "Кол-во", "Назначение"),
                ("1", "Шкаф ШЭ", "шт", "2", "Для управления"),
            ],
        ),
    )

    result = extract(make_doc("files/spec.docx"), path)

    assert result.machines == []
    assert [position.name for position in result.positions] == ["Шкаф ШЭ"]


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


def _works(tmp_path: Path, name: str, unit: str, quantity: str):
    document = Document()
    table = document.add_table(rows=2, cols=4)
    for cell, text in zip(table.rows[0].cells, ("№", "Наименование", "Ед. изм.", "Кол-во")):
        cell.text = text
    for cell, text in zip(table.rows[1].cells, ("1", name, unit, quantity)):
        cell.text = text
    path = tmp_path / "works.docx"
    document.save(path)
    result = extract(make_doc("files/works.docx"), path)
    assert result.positions == []
    return [(work.name, work.quantity, work.unit, work.mixed) for work in result.works]


def test_each_quantity_gives_its_own_work(tmp_path: Path) -> None:
    """Несколько количеств в ячейке — несколько работ с общим началом названия."""
    works = _works(tmp_path, "Прокладка шнура в т.ч.:\n- в лотке\n- в трубе", "м\n\nм", "80\n\n632")
    assert works == [
        ("Прокладка шнура в т.ч. в лотке", 80, "м", None),
        ("Прокладка шнура в т.ч. в трубе", 632, "м", None),
    ]
    assert _works(tmp_path, "Монтаж полки\nМонтаж рейки", "шт", "2\n5") == [
        ("Монтаж полки", 2, "шт", None),
        ("Монтаж рейки", 5, "шт", None),
    ]


@pytest.mark.parametrize("name", ["Прокладка шнура", "Прокладка шнура в лотке\nи в трубе"])
def test_unmatched_quantities_are_kept_as_text(tmp_path: Path, name: str) -> None:
    """Числа, которым не нашлось названий, не угадываются и не пропадают."""
    assert _works(tmp_path, name, "м", "80\n632") == [(" ".join(name.split()), None, "м", "80 / 632")]


@pytest.mark.parametrize("name", ["Прокладка резиновая", "Монтажная пена"])
def test_goods_like_work_stay_positions(tmp_path: Path, name: str) -> None:
    """Прокладка-изделие и монтажная пена — материалы."""
    document = Document()
    table = document.add_table(rows=2, cols=3)
    for row, texts in zip(table.rows, (("Наименование", "Ед. изм.", "Кол-во"), (name, "шт", "4"))):
        for cell, text in zip(row.cells, texts):
            cell.text = text
    document.save(tmp_path / "goods.docx")
    result = extract(make_doc("files/goods.docx"), tmp_path / "goods.docx")
    assert [position.name for position in result.positions] == [name]
