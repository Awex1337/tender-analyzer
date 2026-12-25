"""Лист, который не разобрался, не лишает перечень остальных листов документа."""

from __future__ import annotations

from pathlib import Path

import pytest
from reportlab.pdfgen import canvas

from pdf_helpers import draw_table, make_pdf_cyr
from tender.config import work_dir
from tender.extract import pdf_spec
from tender.extract.run import run_extract
from tender.ingest.inventory import load_inventory
from tender.ingest.pipeline import build_inventory
from tender.pdf import spec_pages
from tender.schema import load_positions

_BAD_PAGE = 2


def _sheet(name: str):
    """Лист со спецификацией из одной строки."""

    def draw(c: canvas.Canvas, font: str) -> None:
        c.setFont(font, 11)
        c.drawString(60, 795, "Спецификация оборудования")
        rows = [["Поз.", "Наименование", "Ед. изм.", "Кол."], ["1", name, "шт", "3"]]
        draw_table(c, font, 40, 780, [50.0, 200.0, 70.0, 70.0], rows)

    return draw


@pytest.fixture
def raw(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Папка документов тендера ``t``."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    folder = tmp_path / "tenders" / "t" / "raw"
    folder.mkdir(parents=True)
    return folder


def _fail_on_bad_page(real, number_of):
    """Функция ``real``, которая на листе ``_BAD_PAGE`` завершается ошибкой."""

    def call(*args, **kwargs):
        if number_of(args) == _BAD_PAGE:
            raise ValueError("сбой разбора")
        return real(*args, **kwargs)

    return call


def _by_layout(args) -> int:
    return args[0].number


def _by_number(args) -> int:
    return args[1]


def _by_context(args) -> int:
    return args[1].page


@pytest.mark.parametrize("name", ["Схема щита.pdf", "Опросный лист.pdf"])
@pytest.mark.parametrize(
    ("function", "number_of"),
    [
        ("find_tables", _by_layout),
        ("layout_from_pdf_page", _by_number),
        ("table_positions", _by_context),
    ],
)
def test_other_sheets_are_read(
    raw: Path, monkeypatch: pytest.MonkeyPatch, name: str, function: str, number_of
) -> None:
    """Ошибка на листе 2: листы 1 и 3 читаются, лист 2 назван в предупреждении."""
    make_pdf_cyr(raw / name, [_sheet("Реле"), _sheet("Щит"), _sheet("Лампа")])
    build_inventory(raw, work_dir("t"), "t")
    monkeypatch.setattr(pdf_spec, function, _fail_on_bad_page(getattr(pdf_spec, function), number_of))

    warnings = run_extract("t").warnings

    names = {p.name for p in load_positions(work_dir("t") / "positions.json").positions}
    assert {"Реле", "Лампа"} <= names
    assert "Щит" not in names
    assert [text for text in warnings if "сбой разбора" in text] == [
        f"{name}: стр. 2 — таблицы не разобраны, проверьте лист вручную: сбой разбора"
    ]


def test_hidden_specs_survive_bad_sheet(raw: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Поиск спецификаций в неузнанном документе: сбойный лист не отменяет остальные."""
    make_pdf_cyr(raw / "Раздел 4.pdf", [_sheet("Реле"), _sheet("Щит"), _sheet("Лампа")])
    monkeypatch.setattr("tender.ingest.pipeline._classify_records", _forget_types)
    monkeypatch.setattr(
        spec_pages, "find_tables", _fail_on_bad_page(spec_pages.find_tables, _by_layout)
    )

    build_inventory(raw, work_dir("t"), "t")

    record = load_inventory(work_dir("t") / "inventory.json").documents[0]
    assert record.spec_pages == [1, 3]
    assert record.relevant
    assert "стр. 2 — таблицы не разобраны, проверьте лист вручную: сбой разбора" in record.warnings


def test_specs_inside_project_volume_are_found(raw: Path) -> None:
    """Том проекта сам не читается, но спецификация внутри него находится."""
    make_pdf_cyr(raw / "100-ПД-КР т2.pdf", [_sheet("Реле")])
    make_pdf_cyr(raw / "100-ПД-ООС т6.pdf", [lambda c, font: None])

    build_inventory(raw, work_dir("t"), "t")

    found = {r.path: r for r in load_inventory(work_dir("t") / "inventory.json").documents}
    assert found["100-ПД-КР т2.pdf"].spec_pages == [1]
    assert found["100-ПД-КР т2.pdf"].relevant
    assert not found["100-ПД-ООС т6.pdf"].relevant


def _forget_types(records, heads) -> None:
    """Оставить документы неузнанными: проверяется поиск спецификаций внутри."""
