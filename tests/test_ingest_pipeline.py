"""Тесты сборки описи пакета тендера на синтетических данных."""

from __future__ import annotations

import shutil
import zipfile
from pathlib import Path

import openpyxl
import pytest
from docx import Document

from ingest_helpers import make_pdf
from tender.ingest.inventory import DocType, load_inventory
from tender.ingest.pipeline import NO_TECH_PART, build_inventory, format_table
from tender.cli import main

# Имена файлов синтетического пакета тендера.
_VOR_XLSX = "Приложение_ВОР изм 2.xlsx"
_VOR_PDF = "15ВОР изм 2.pdf"
_TECH_DOCX = "ТЧЗД.docx"
_TECH_COPY = "копия/ТЧЗД.docx"
_BOOK = "Расчет.xlsx"
_PACKAGE = "пакет.zip"
_OL_PDF = "пакет__unpacked/12ол1.pdf"


def _snapshot(root: Path) -> dict[str, bytes]:
    """Содержимое всех файлов ``root`` как отображение posix-пути в байты."""
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _write_vor(path: Path) -> Path:
    """Книга с листом «ВОР» и ведомостью объёмов работ."""
    book = openpyxl.Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.title = "ВОР"
    sheet["A1"] = "Ведомость объемов работ"
    book.save(path)
    return path


def _write_book(path: Path) -> Path:
    """Книга расчёта с листом «Мат»."""
    book = openpyxl.Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.title = "Мат"
    sheet["A1"] = "Локальный сметный расчёт"
    book.save(path)
    return path


def _write_tech(path: Path) -> Path:
    """Техническое задание в формате docx."""
    document = Document()
    document.add_paragraph("Техническое задание")
    document.save(path)
    return path


def _write_package(path: Path, tmp_path: Path) -> Path:
    """ZIP-архив с одним PDF внутри."""
    inner = make_pdf(tmp_path / "12ол1.pdf", ["Опросный лист"])
    with zipfile.ZipFile(path, "w") as archive:
        archive.write(inner, arcname="12ол1.pdf")
    return path


@pytest.fixture()
def raw_dir(tmp_path: Path) -> Path:
    """Синтетическая папка пакета тендера."""
    raw = tmp_path / "raw"
    raw.mkdir()

    _write_vor(raw / _VOR_XLSX)
    make_pdf(raw / _VOR_PDF, ["A" * 200])
    tech = _write_tech(raw / _TECH_DOCX)
    copy = raw / "копия"
    copy.mkdir()
    shutil.copy(tech, copy / _TECH_DOCX)
    _write_book(raw / _BOOK)
    _write_package(raw / _PACKAGE, tmp_path)

    return raw


def test_build_inventory_leaves_raw_untouched(raw_dir: Path, tmp_path: Path) -> None:
    before = _snapshot(raw_dir)

    build_inventory(raw_dir, tmp_path / "work" / "t1", "t1")

    assert _snapshot(raw_dir) == before


def test_inventory_is_saved_and_loadable(raw_dir: Path, tmp_path: Path) -> None:
    work = tmp_path / "work" / "t1"

    build_inventory(raw_dir, work, "t1")

    assert (work / "inventory.json").is_file()
    stored = load_inventory(work / "inventory.json")
    assert stored.tender == "t1"
    assert stored.documents


def test_vor_is_relevant_and_its_pdf_copy_is_a_duplicate(
    raw_dir: Path, tmp_path: Path
) -> None:
    inv = build_inventory(raw_dir, tmp_path / "work" / "t1", "t1")
    by_path = {record.path: record for record in inv.documents}

    xlsx = by_path[_VOR_XLSX]
    assert xlsx.doc_type == DocType.VOR
    assert xlsx.relevant is True

    pdf = by_path[_VOR_PDF]
    assert pdf.duplicate_of == _VOR_XLSX
    assert pdf.duplicate_reason == "same_doc_other_format"
    assert pdf.relevant is False


def test_identical_docx_files_are_duplicates(raw_dir: Path, tmp_path: Path) -> None:
    inv = build_inventory(raw_dir, tmp_path / "work" / "t1", "t1")
    by_path = {record.path: record for record in inv.documents}

    tech = by_path[_TECH_DOCX]
    assert tech.doc_type == DocType.TECH_PART
    assert tech.relevant is True

    copy = by_path[_TECH_COPY]
    assert copy.duplicate_of == _TECH_DOCX
    assert copy.duplicate_reason == "same_hash"
    assert copy.relevant is False


def test_answer_book_is_marked_and_reported(raw_dir: Path, tmp_path: Path) -> None:
    inv = build_inventory(raw_dir, tmp_path / "work" / "t1", "t1")
    by_path = {record.path: record for record in inv.documents}

    book = by_path[_BOOK]
    assert book.doc_type == DocType.ANSWER_BOOK
    assert book.relevant is False
    assert "в raw лежит книга расчёта — ей место рядом с raw" in inv.warnings


def test_archive_and_its_content_are_classified(raw_dir: Path, tmp_path: Path) -> None:
    inv = build_inventory(raw_dir, tmp_path / "work" / "t1", "t1")
    by_path = {record.path: record for record in inv.documents}

    assert by_path[_PACKAGE].doc_type == DocType.ARCHIVE
    assert by_path[_OL_PDF].doc_type == DocType.QUESTIONNAIRE


def test_keep_reuses_stored_inventory(raw_dir: Path, tmp_path: Path) -> None:
    work = tmp_path / "work" / "t1"
    first = build_inventory(raw_dir, work, "t1")

    marker = work / "files" / "marker.txt"
    marker.write_text("x")

    again = build_inventory(raw_dir, work, "t1", keep=True)

    assert marker.is_file()
    assert again.created_at == first.created_at
    assert [record.path for record in again.documents] == [
        record.path for record in first.documents
    ]


def test_work_dir_inside_raw_dir_is_rejected(raw_dir: Path) -> None:
    with pytest.raises(ValueError):
        build_inventory(raw_dir, raw_dir / "work", "t1")


def test_missing_raw_dir_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        build_inventory(tmp_path / "нет", tmp_path / "work", "t1")


def test_format_table_lists_types(raw_dir: Path, tmp_path: Path) -> None:
    inv = build_inventory(raw_dir, tmp_path / "work" / "t1", "t1")

    text = format_table(inv)

    assert "VOR" in text
    assert "ANSWER_BOOK" in text


def test_incomplete_package_is_reported(tmp_path: Path) -> None:
    """Нет технической части — предупреждение, непрочитанные документы — списком с причиной."""
    raw = tmp_path / "raw"
    raw.mkdir()
    _write_vor(raw / _VOR_XLSX)
    letter = Document()
    letter.add_paragraph("Письмо")
    letter.save(raw / "Информация.docx")
    spec = Document()
    spec.add_paragraph("Спецификация оборудования и материалов")
    spec.save(raw / "Приложение.docx")
    (raw / "лист.dwg").write_bytes(b"dwg")

    inv = build_inventory(raw, tmp_path / "work", "t1")
    text = format_table(inv)

    assert NO_TECH_PART in load_inventory(tmp_path / "work" / "inventory.json").warnings
    assert {r.path for r in inv.documents if r.relevant} == {_VOR_XLSX, "Приложение.docx"}
    unread = text.split("Не будут прочитаны:")[1]
    assert "лист.dwg: " in unread and "Информация.docx: программа не поняла" in unread
    assert "Приложение.docx" not in unread

    _write_tech(raw / _TECH_DOCX)
    assert NO_TECH_PART not in build_inventory(raw, tmp_path / "work", "t1").warnings


def _write_raw_tender(raw: Path, tmp_path: Path) -> None:
    """Синтетический пакет тендера в папке ``raw``."""
    raw.mkdir(parents=True)
    _write_vor(raw / _VOR_XLSX)
    make_pdf(raw / _VOR_PDF, ["A" * 200])
    _write_tech(raw / _TECH_DOCX)
    _write_book(raw / _BOOK)
    _write_package(raw / _PACKAGE, tmp_path)


def test_cli_ingest_builds_inventory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    _write_raw_tender(tmp_path / "tenders" / "t1" / "raw", tmp_path)

    code = main(["ingest", "--tender", "t1"])

    assert code == 0
    printed = capsys.readouterr().out
    assert "VOR" in printed
    assert (tmp_path / "work" / "t1" / "inventory.json").is_file()


def test_cli_ingest_missing_tender_reports_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))

    code = main(["ingest", "--tender", "нет-такого"])

    assert code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Ошибка" in captured.err
