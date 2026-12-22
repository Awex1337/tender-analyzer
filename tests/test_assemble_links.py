"""Тесты рангов источников и привязки чертежей к строкам ВОР по шифру."""

from __future__ import annotations

from tender.assemble.merge import link_by_code, source_rank
from tender.schema import Position, SourceRef


def _pos(
    name: str,
    *,
    file: str = "TECH/1.pdf",
    page: int | None = None,
    table: int | None = None,
    sheet: str | None = None,
    sheet_code: str | None = None,
    note: str | None = None,
    section: str | None = None,
    quantity: float | None = None,
    unit: str | None = None,
    ocr: bool = False,
) -> Position:
    """Позиция перечня с одной ссылкой на источник."""
    return Position(
        name=name,
        quantity=quantity,
        unit=unit,
        note=note,
        section=section,
        sources=[
            SourceRef(
                file=file,
                page=page,
                table=table,
                sheet=sheet,
                sheet_code=sheet_code,
                ocr=ocr,
            )
        ],
    )


def _vor(name: str, **kwargs: object) -> Position:
    """Строка ВОР: лист «Лист 1» без номера таблицы."""
    return _pos(name, file="ВОР.xlsx", sheet="Лист 1", table=None, **kwargs)  # type: ignore[arg-type]


def test_source_rank_of_every_kind() -> None:
    """Ранги: чертёж DOCX, таблица PDF, строка ВОР, опросный лист, текст."""
    assert source_rank(_pos("Кабель", file="TECH/1.docx", table=2)) == 1
    assert source_rank(_pos("Лежень Б-16", page=3, table=1)) == 2
    assert source_rank(_vor("Лежень железобетонный Б-1,6")) == 3
    assert source_rank(_pos("Опросный лист", page=5, table=None)) == 4
    assert source_rank(_pos("Кабель", file="ТЕХ.Часть.docx", table=None)) == 5


def test_source_rank_of_ocr_scan() -> None:
    """Скан с распознаванием получает надбавку: таблица PDF — 12."""
    assert source_rank(_pos("Лежень Б-16", page=3, table=1, ocr=True)) == 12


def test_source_rank_without_sources() -> None:
    """Позиция без ссылок считается текстом."""
    assert source_rank(Position(name="Кабель", sources=[])) == 5


def test_link_by_code_matches_vor_row() -> None:
    """Чертёж с шифром привязывается к строке ВОР с этим шифром в разделе."""
    drawing = _pos("Лежень Б-16", page=3, table=1, sheet_code="АБ-12-КР", quantity=6, unit="шт")
    row = _vor(
        "Лежень железобетонный Б-1,6",
        section="Фундаменты АБ-12-КР",
        quantity=6,
        unit="шт",
    )
    assert link_by_code([drawing, row]) == {0: 1}


def test_link_skipped_when_quantity_differs() -> None:
    """Расхождение количества 6 против 7 не даёт привязки."""
    drawing = _pos("Лежень Б-16", page=3, table=1, sheet_code="АБ-12-КР", quantity=6, unit="шт")
    row = _vor(
        "Лежень железобетонный Б-1,6",
        section="Фундаменты АБ-12-КР",
        quantity=7,
        unit="шт",
    )
    assert link_by_code([drawing, row]) == {}


def test_link_skipped_when_code_absent() -> None:
    """Шифр чертежа отсутствует в разделе и примечании строки ВОР."""
    drawing = _pos("Лежень Б-16", page=3, table=1, sheet_code="АБ-12-КР", quantity=6, unit="шт")
    row = _vor("Лежень железобетонный Б-1,6", section="Фундаменты", quantity=6, unit="шт")
    assert link_by_code([drawing, row]) == {}


def test_link_skipped_when_name_differs() -> None:
    """Другой предмет («Плита» вместо «Лежень») не привязывается."""
    drawing = _pos("Лежень Б-16", page=3, table=1, sheet_code="АБ-12-КР", quantity=6, unit="шт")
    row = _vor("Плита Б-1,6", section="Фундаменты АБ-12-КР", quantity=6, unit="шт")
    assert link_by_code([drawing, row]) == {}


def test_two_pages_link_to_two_rows() -> None:
    """Две страницы чертежей привязываются к двум разным строкам ВОР."""
    first = _pos("Щебень 20-40 мм", page=3, table=1, sheet_code="АБ-12-КР1", quantity=10, unit="м3")
    second = _pos("Щебень 20-40 мм", page=4, table=1, sheet_code="АБ-12-КР2", quantity=10, unit="м3")
    row_one = _vor("Щебень 20-40 мм", section="АБ-12-КР1", quantity=10, unit="м3")
    row_two = _vor("Щебень 20-40 мм", section="АБ-12-КР2", quantity=10, unit="м3")
    assert link_by_code([first, second, row_one, row_two]) == {0: 2, 1: 3}


def test_questionnaire_link_uses_note_only() -> None:
    """Опросный лист привязывается по шифру в примечании, количество не сверяется."""
    quest = _pos("Опросный лист", page=5, table=None, sheet_code="АБ-12-ОЛ1", quantity=1)
    row = _vor(
        "Стеллаж",
        note="согласно АБ-12-ОЛ1",
        quantity=4,
        unit="шт",
    )
    assert link_by_code([quest, row]) == {0: 1}


def test_one_row_gets_one_link() -> None:
    """Два чертежа, подходящие к одной строке ВОР, дают одну привязку."""
    first = _pos("Лежень Б-16", page=3, table=1, sheet_code="АБ-12-КР", quantity=6, unit="шт")
    second = _pos("Лежень Б-16", page=4, table=1, sheet_code="АБ-12-КР", quantity=6, unit="шт")
    row = _vor(
        "Лежень железобетонный Б-1,6",
        section="Фундаменты АБ-12-КР",
        quantity=6,
        unit="шт",
    )
    assert link_by_code([first, second, row]) == {0: 2}


def test_positions_without_code_are_skipped() -> None:
    """Позиции без ссылок и без шифра пропускаются без ошибок."""
    bare = Position(name="Кабель", sources=[])
    no_code = _pos("Лежень Б-16", page=3, table=1, quantity=6, unit="шт")
    row = _vor(
        "Лежень железобетонный Б-1,6",
        section="Фундаменты АБ-12-КР",
        quantity=6,
        unit="шт",
    )
    assert link_by_code([bare, no_code, row]) == {}
