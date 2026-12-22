"""Тесты сборки итоговых позиций предмета: :func:`tender.assemble.merge.build_positions`."""

from __future__ import annotations

import pytest

from tender.assemble.merge import Item, build_positions
from tender.schema import Category, Position, SourceRef


def _src(file: str, **kwargs: object) -> SourceRef:
    """Ссылка на источник с указанным файлом."""
    return SourceRef(file=file, **kwargs)  # type: ignore[arg-type]


def _vor_row(
    name: str,
    quantity: float,
    unit: str = "м",
    sheet: str = "Лист 1",
    file: str = "vor.xlsx",
    **kwargs: object,
) -> Position:
    """Строка ВОР: лист задан, таблица отсутствует."""
    return Position(
        name=name,
        quantity=quantity,
        unit=unit,
        sources=[_src(file, sheet=sheet)],
        **kwargs,  # type: ignore[arg-type]
    )


def _docx_row(
    name: str,
    quantity: float | None = None,
    unit: str | None = None,
    table: int | None = 1,
    file: str = "spec.docx",
    **kwargs: object,
) -> Position:
    """Строка таблицы DOCX."""
    return Position(
        name=name,
        quantity=quantity,
        unit=unit,
        sources=[_src(file, table=table)],
        **kwargs,  # type: ignore[arg-type]
    )


def test_docx_and_vor_quantity_conflict() -> None:
    """760 м из DOCX и 750 м из ВОР: одна позиция, конфликт количества."""
    docx = _docx_row("Кабель ВВГнг(А)-3х10", 760.0, "м")
    vor = _vor_row("Кабель ВВГнг(А)-3х10", 750.0, "м")
    item = Item(members=[docx, vor], rows=[[docx], [vor]])

    result = build_positions(item)

    assert len(result) == 1
    assert result[0].quantity == 760.0
    assert result[0].qty_conflict is True
    assert result[0].quantity_by_source == {"spec.docx": "760 м", "vor.xlsx": "750 м"}


def test_two_docx_rows_keep_separate_positions() -> None:
    """24 шт и 9 шт в одной таблице DOCX остаются двумя позициями."""
    first = _docx_row("Лист стальной 08пс", 24.0, "шт")
    second = _docx_row("Лист стальной 08пс", 9.0, "шт")
    vor = _vor_row("Лист стальной 08пс", 33.0, "шт")
    item = Item(
        members=[first.model_copy(update={"quantity": 33.0}), vor],
        rows=[[first, second], [vor]],
    )

    result = build_positions(item)

    assert [p.quantity for p in result] == [24.0, 9.0]
    assert all(p.qty_conflict is False for p in result)
    for position in result:
        files = {src.file for src in position.sources}
        assert files == {"spec.docx", "vor.xlsx"}


def test_vor_rows_are_summed() -> None:
    """Три строки ВОР на одном листе складываются в одну позицию."""
    rows = [
        _vor_row("Канат стальной", 600.0),
        _vor_row("Канат стальной", 2905.0),
        _vor_row("Канат стальной", 35.0),
    ]
    item = Item(members=[rows[0].model_copy(update={"quantity": 3540.0})], rows=[rows])

    result = build_positions(item)

    assert len(result) == 1
    assert result[0].quantity == 3540.0
    assert "summed" in result[0].flags
    assert result[0].note == "сложено: 600 + 2905 + 35"


def test_different_units_flagged() -> None:
    """5 шт из DOCX и 10 кг из ВОР: флаг ``units_differ``, конфликта нет."""
    docx = _docx_row("Оборудование", 5.0, "шт")
    vor = _vor_row("Оборудование", 10.0, "кг")
    item = Item(members=[docx, vor], rows=[[docx], [vor]])

    result = build_positions(item)

    assert len(result) == 1
    assert "units_differ" in result[0].flags
    assert result[0].qty_conflict is False


def test_unit_taken_from_other_member() -> None:
    """Единица берётся от другого члена, если у главной её нет."""
    docx = _docx_row("Болт М12", 10.0)
    vor = _vor_row("Болт М12", 10.0, "шт")
    item = Item(members=[docx, vor], rows=[[docx], [vor]])

    result = build_positions(item)

    assert len(result) == 1
    assert result[0].unit == "шт"


def test_empty_fields_taken_from_other_member() -> None:
    """Пустые категория, раздел и ГОСТ берутся от другого члена."""
    docx = _docx_row(
        "Болт М12",
        10.0,
        "шт",
        category=Category.MATERIAL,
        section="Раздел 2",
        gost="ГОСТ 7798-70",
    )
    vor = _vor_row("Болт М12", 10.0, "шт")
    item = Item(members=[vor, docx], rows=[[vor], [docx]])

    result = build_positions(item)

    assert len(result) == 1
    assert result[0].category == Category.MATERIAL
    assert result[0].section == "Раздел 2"
    assert result[0].gost == "ГОСТ 7798-70"


def test_confidence_bonus_for_two_files() -> None:
    """Доверенность 0.8 и 0.9 в двух файлах даёт 0.95."""
    docx = _docx_row("Профиль", 4.0, "м", confidence=0.8)
    vor = _vor_row("Профиль", 4.0, "м", confidence=0.9)
    item = Item(members=[docx, vor], rows=[[docx], [vor]])

    result = build_positions(item)

    assert result[0].confidence == pytest.approx(0.95)


def test_ocr_source_adds_flag() -> None:
    """Скан с распознаванием даёт флаг ``ocr``."""
    scan = _docx_row("Схема", 3.0, "шт")
    scan.sources[0].ocr = True
    vor = _vor_row("Схема", 3.0, "шт")
    item = Item(members=[scan, vor], rows=[[scan], [vor]])

    result = build_positions(item)

    assert "ocr" in result[0].flags


def test_position_without_sources() -> None:
    """Предмет из одной позиции без источников возвращается как есть."""
    only = Position(name="Заглушка", quantity=2.0, unit="шт")
    item = Item(members=[only], rows=[[only]])

    result = build_positions(item)

    assert len(result) == 1
    assert result[0].name == "Заглушка"
    assert result[0].quantity == 2.0
    assert result[0].sources == []


def test_main_member_has_best_rank() -> None:
    """Чертёж с рангом 2 главнее строки ВОР: имя и количество берутся от чертежа."""
    vor = _vor_row("Щебень фракции 20-40", 10.0, "м3")
    pdf = _docx_row("Щебень гранитный", 12.0, "м3", table=1, file="spec.pdf")
    pdf.sources[0].page = 3
    item = Item(members=[vor, pdf], rows=[[vor], [pdf]])

    result = build_positions(item)

    assert len(result) == 1
    assert result[0].name == "Щебень гранитный"
    assert result[0].quantity == 12.0
    assert result[0].qty_conflict is True
    assert result[0].sources[0].file == "spec.pdf"
    assert {src.file for src in result[0].sources} == {"spec.pdf", "vor.xlsx"}
    assert item.members[0] is vor


def test_equal_rank_keeps_order() -> None:
    """Одинаковый ранг сохраняет порядок: главная остаётся первой."""
    first = _docx_row("Профиль стальной", 4.0, "м", file="a.docx")
    second = _docx_row("Профиль стальной", 6.0, "м", file="b.docx")
    item = Item(members=[first, second], rows=[[first], [second]])

    result = build_positions(item)

    assert len(result) == 1
    assert result[0].name == "Профиль стальной"
    assert result[0].quantity == 4.0
    assert result[0].sources[0].file == "a.docx"


def test_input_item_is_unchanged() -> None:
    """Входной предмет и его позиции не изменяются."""
    docx = _docx_row("Уголок 50х50", 760.0, "м", note="примечание")
    vor = _vor_row("Уголок 50х50", 750.0, "м")
    item = Item(members=[docx, vor], rows=[[docx], [vor]])
    snapshot = [p.model_dump() for p in item.members]

    build_positions(item)

    assert [p.model_dump() for p in item.members] == snapshot
    assert docx.note == "примечание"
    assert docx.flags == []
    assert vor.flags == []
