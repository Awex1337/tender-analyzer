"""Спецификации внутри разделов проекта: отбор документа, страниц и таблиц."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

import pytest
from reportlab.lib.pagesizes import A3, landscape
from reportlab.pdfgen import canvas

from pdf_helpers import draw_table, make_pdf_cyr
from tender.composition import check_composition
from tender.config import work_dir
from tender.extract.run import run_extract
from tender.ingest.inventory import DocType, DocumentRecord, load_inventory
from tender.ingest.overrides import DocOverride, apply_overrides
from tender.ingest.pipeline import build_inventory
from tender.pdf.spec_pages import is_spec_table, is_supply_like, may_have_spec
from tender.pdf.table import RawTable, detect_roles
from tender.schema import load_positions

Draw = Callable[[canvas.Canvas, str], None]

_FORM = ["Марка, поз.", "Обозначение", "Наименование", "Кол.", "Масса ед., кг", "Примечание"]
_BLOCKS = [["ФБ1", "Серия 1", "Блок фундаментный", "8", "1200", ""], ["П1", "ГОСТ 1-90", "Плита перекрытия", "24", "310", ""]]
_LIST = ["Поз.", "Наименование", "Ед. изм.", "Кол.", "Примечание"]
_CURBS = [["1", "Камень бортовой", "м", "120", ""], ["2", "Щебень", "м3", "45", ""]]
_MACHINES = ["№ п/п", "Наименование", "Марка", "Кол.", "Масса, т"]


def _table(caption: str, header: list[str], rows: list[list[str]], y: float = 780.0) -> Draw:
    """Страница с подписью и таблицей на линиях."""

    def draw(c: canvas.Canvas, font: str) -> None:
        c.setFont(font, 11)
        c.drawString(60, y + 15, caption)
        draw_table(c, font, 40, y, [90.0, 170.0, 170.0, 60.0, 90.0, 90.0][: len(header)], [header, *rows])

    return draw


def _text(line: str) -> Draw:
    """Страница обычного текста."""

    def draw(c: canvas.Canvas, font: str) -> None:
        c.setFont(font, 11)
        for number in range(20):
            c.drawString(60, 780 - number * 15, line)

    return draw


def _both(*draws: Draw) -> Draw:
    """Несколько рисунков на одной странице."""

    def draw(c: canvas.Canvas, font: str) -> None:
        for item in draws:
            item(c, font)

    return draw


_PROSE = _text("Настоящий раздел содержит описание принятых решений и обоснование их выбора.")


def _raw(caption: str, header: list[str], row: list[str], sheet_title: str = "") -> RawTable:
    """Таблица без файла: шапка, подпись и одна строка."""
    return RawTable(
        page=1, header=header, roles=detect_roles(header), caption=caption, rows=[row], sheet_title=sheet_title
    )


@pytest.fixture
def raw(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Папка документов тендера ``t``."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    folder = tmp_path / "tenders" / "t" / "raw"
    folder.mkdir(parents=True)
    return folder


def _process(raw: Path) -> tuple[dict[str, DocumentRecord], list[tuple[str, float | None, int | None]]]:
    """Опись и позиции (название, количество, страница) после разбора."""
    build_inventory(raw, work_dir("t"), "t")
    run_extract("t")
    documents = load_inventory(work_dir("t") / "inventory.json").documents
    positions = load_positions(work_dir("t") / "positions.json").positions
    return {doc.path: doc for doc in documents}, [
        (p.name, p.quantity, p.sources[0].page) for p in positions
    ]


@pytest.mark.parametrize("name", ["00-КР изм 2.pdf", "Раздел 4.pdf", "том конструкции.pdf"])
def test_spec_deep_inside_document(raw: Path, name: str) -> None:
    """Спецификация далеко от начала находится, какое бы имя ни было у файла."""
    spec = _table("Спецификация элементов фундаментов", _FORM, _BLOCKS)
    make_pdf_cyr(raw / name, [_PROSE, _PROSE, _PROSE, spec, _PROSE], landscape(A3))

    documents, positions = _process(raw)

    record = documents[name]
    assert record.doc_type is DocType.SPEC_DRAWING
    assert record.relevant
    assert record.spec_pages == [4]
    assert "разбираются только спецификации: стр. 4" in record.warnings
    assert positions == [("Блок фундаментный", 8.0, 4), ("Плита перекрытия", 24.0, 4)]


def test_only_spec_tables_are_taken(raw: Path) -> None:
    """Машины и отходы того же раздела в перечень не попадают, даже с той же страницы."""
    machines = _table("Потребность в машинах и механизмах", _MACHINES, [["1", "Кран", "К-1", "1", "25"]], 780)
    curbs = _table("Ведомость материалов", _LIST, _CURBS, 600)
    waste = _table("Перечень отходов", ["Наименование отхода", "Код", "Количество, т/год"], [["Лом", "1", "2"]])
    make_pdf_cyr(raw / "Раздел 2.pdf", [_PROSE, _both(machines, curbs), waste], landscape(A3))

    documents, positions = _process(raw)

    assert documents["Раздел 2.pdf"].spec_pages == [2]
    assert positions == [("Камень бортовой", 120.0, 2), ("Щебень", 45.0, 2)]


def test_document_without_spec_stays_out(raw: Path) -> None:
    """Раздел, где есть только посторонние таблицы, не участвует."""
    machines = _table("Потребность в машинах и механизмах", _MACHINES, [["1", "Кран", "К-1", "1", "25"]])
    make_pdf_cyr(raw / "Раздел 6.pdf", [_PROSE, machines], landscape(A3))

    documents, positions = _process(raw)

    record = documents["Раздел 6.pdf"]
    assert (record.doc_type, record.relevant, record.spec_pages) == (DocType.UNKNOWN, False, [])
    assert positions == []


def test_document_known_by_name_is_read_whole(raw: Path) -> None:
    """Чертёж, найденный по имени, читается целиком, как раньше."""
    odd = _table("Состав щита", ["Поз.", "Наименование", "Кол."], [["1", "Реле", "3"]])
    make_pdf_cyr(raw / "Схема щита.pdf", [_table("Спецификация", _FORM, _BLOCKS), odd], landscape(A3))

    documents, positions = _process(raw)

    assert documents["Схема щита.pdf"].spec_pages == []
    assert ("Реле", 3.0, 2) in positions


def test_scan_inside_spec_document_is_reported(raw: Path) -> None:
    """Скан в нужном документе не пропускается молча: он читается или даёт предупреждение."""

    def scan(c: canvas.Canvas, font: str) -> None:
        c.rect(100, 100, 300, 300, fill=1)

    spec = _table("Спецификация", _FORM, _BLOCKS)
    make_pdf_cyr(raw / "Раздел 4.pdf", [_PROSE, _PROSE, spec, scan], landscape(A3))
    build_inventory(raw, work_dir("t"), "t")

    warnings = run_extract("t").warnings

    assert warnings == ["Раздел 4.pdf: стр. 4 — скан, OCR отключён, страница пропущена"]


def test_manual_type_removes_page_limit() -> None:
    """Если тип задал человек, документ читается целиком; участие само по себе страниц не меняет."""
    from datetime import datetime

    from tender.ingest.inventory import Inventory

    record = DocumentRecord(
        path="а.pdf", ext=".pdf", size=1, sha256="x", doc_type=DocType.SPEC_DRAWING, relevant=True, spec_pages=[4]
    )
    inventory = Inventory(tender="t", created_at=datetime.now(), documents=[record])

    for doc_type in (DocType.VOR, DocType.SPEC_DRAWING):
        typed = apply_overrides(inventory, {"а.pdf": DocOverride(doc_type=doc_type)})
        assert typed.documents[0].spec_pages == []

    same = apply_overrides(inventory, {"а.pdf": DocOverride(relevant=True)})
    assert same.documents[0].spec_pages == [4]


@pytest.mark.parametrize(
    ("caption", "header", "row"),
    [
        ("", _FORM, _BLOCKS[0]),
        ("", ["Поз.", "Обозначение", "Наименование", "Кол.", "Масса ед., кг"], ["1", "А", "Уголок", "4", "2"]),
        ("", ["Позиция", "Наименование и техническая характеристика", "Ед. изм.", "Количество"], ["1", "Щит", "шт", "1"]),
        ("Спецификация оборудования", ["Наименование", "Ед. изм.", "Кол."], ["Щит", "шт", "1"]),
        ("Ведомость материалов", _LIST, _CURBS[0]),
        ("Ведомость основных строительных материалов", _LIST, _CURBS[0]),
        ("Ведомость покрытий", _LIST, _CURBS[0]),
    ],
)
def test_spec_tables(caption: str, header: list[str], row: list[str]) -> None:
    """Спецификация узнаётся по форме шапки или по подписи."""
    assert is_spec_table(_raw(caption, header, row))


@pytest.mark.parametrize(
    ("caption", "header", "row"),
    [
        ("Потребность в машинах", _MACHINES, ["1", "Кран", "К-1", "1", "25"]),
        ("Ведомость потребности в материалах", _LIST, _CURBS[0]),
        ("Ведомость объёмов земляных работ", _LIST, _CURBS[0]),
        ("Ведомость объемов строительных и монтажных работ", _LIST, _CURBS[0]),
        ("Экспликация зданий", _FORM, _BLOCKS[0]),
        ("", ["Поз.", "Наименование", "Кол.", "Масса", "Назначение"], ["1", "Кран", "1", "25", "монтаж"]),
        ("Спецификация", ["Наименование", "Масса", "Поз.", "Количество, т/год"], ["Лом", "1", "1", "2"]),
        ("", ["Наименование", "Ед. изм.", "Кол."], ["Щит", "шт", "1"]),
        ("Спецификация", _FORM, ["", "", "Материалы", "", "", ""]),
        ("Спецификация", ["Поз.", "Наименование", "Примечание"], ["1", "Щит", ""]),
    ],
)
def test_other_tables(caption: str, header: list[str], row: list[str]) -> None:
    """Машины, отходы, объёмы работ и пустые таблицы спецификацией не считаются."""
    assert not is_spec_table(_raw(caption, header, row))


def test_sheet_title_counts_as_caption() -> None:
    """Подпись может стоять только в штампе листа."""
    header = ["Наименование", "Ед. изм.", "Кол."]

    assert is_spec_table(_raw("", header, ["Щит", "шт", "1"], "Спецификация оборудования"))
    assert not is_spec_table(_raw("", header, ["Кран", "шт", "1"], "Потребность в механизмах"))


def test_quick_check_of_text() -> None:
    """Разметка строится только для страниц со словами шапки, в том числе с переносами и кракозябрами."""
    header = "Поз. Наименование Кол. Масса"

    assert may_have_spec(header)
    assert may_have_spec("Наимено-\nвание изделия\nКол-во")
    assert may_have_spec(header.encode("cp1251").decode("latin-1"))
    assert not may_have_spec("Описание принятых решений")


@pytest.mark.parametrize("name", ["100-ПД-ООС.pdf", "100-ПД-ОДИ.pdf", "100-ПД-ТБЭ.pdf"])
def test_unnamed_table_in_unread_section_is_reported(raw: Path, name: str) -> None:
    """«Перечень оборудования» в разделе, который не читается: файл просят проверить."""
    listed = _table("Перечень оборудования", _LIST, [["1", "Контейнер", "шт.", "3", ""]])
    make_pdf_cyr(raw / name, [_PROSE, listed])
    inv = build_inventory(raw, work_dir("t"), "t")
    assert not inv.documents[0].relevant and inv.documents[0].other_table_pages == [2]
    assert [item.doubt[-6:] for item in check_composition(inv).doubtful] == ["стр. 2"]


def test_waste_table_is_not_reported(raw: Path) -> None:
    """Отходы и выбросы поставкой быть не могут: о них человека не спрашивают."""
    waste = _table("Перечень образующихся отходов", _LIST, [["1", "Лом", "т", "3", ""]])
    make_pdf_cyr(raw / "100-ПД-ООС.pdf", [_PROSE, waste])
    assert check_composition(build_inventory(raw, work_dir("t"), "t")).doubtful == []


def test_supply_like_tables() -> None:
    """Мягкая проверка берёт перечень с графой «Назначение», но не отходы и не штат."""
    header = ["Поз.", "Наименование", "Назначение", "Кол."]
    assert is_supply_like(_raw("Перечень оборудования", header, ["1", "Насос", "Полив", "2"]))
    assert not is_supply_like(_raw("", ["Наименование", "Класс опасности", "Кол."], ["Лом", "5", "2"]))
    assert not is_supply_like(_raw("", ["Наименование", "Кол., т/год"], ["Лом", "2"]))
    assert not is_supply_like(_raw("Перечень", ["Наименование", "Марка"], ["Насос", "Н1"]))
