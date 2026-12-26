"""Тесты экрана источника: DOCX, XLSX, PDF, отсутствующий файл, несколько источников."""

from __future__ import annotations

import itertools
import json
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

import tender.ui

_SLUG = "test"


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Временный каталог данных с тендером и файлами."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    tenders = tmp_path / "tenders" / _SLUG / "raw"
    tenders.mkdir(parents=True)
    return tmp_path


def _make_docx(path: Path) -> None:
    """DOCX с таблицей из 4 строк."""
    from docx import Document

    doc = Document()
    table = doc.add_table(rows=4, cols=3)
    table.cell(0, 0).text = "Наименование"
    table.cell(0, 1).text = "Кол-во"
    table.cell(0, 2).text = "Ед."
    table.cell(1, 0).text = "Балка Б1"
    table.cell(1, 1).text = "10"
    table.cell(1, 2).text = "т"
    table.cell(2, 0).text = "Колонна К2"
    table.cell(2, 1).text = "5"
    table.cell(2, 2).text = "шт"
    table.cell(3, 0).text = "Ферма Ф3"
    table.cell(3, 1).text = "3"
    table.cell(3, 2).text = "шт"
    doc.save(str(path))


def _make_xlsx(path: Path) -> None:
    """XLSX с одним листом и данными."""
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Лист1"
    ws.append(["Наименование", "Кол-во", "Ед."])
    ws.append(["Балка Б1", 10, "т"])
    ws.append(["Колонна К2", 5, "шт"])
    wb.save(str(path))


def _make_pdf(path: Path) -> None:
    """PDF с одной страницей."""
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    c = canvas.Canvas(str(path), pagesize=A4)
    c.drawString(72, 700, "Test PDF page")
    c.save()


def _write_result(data_dir: Path) -> None:
    """result.json с позициями, ссылающимися на тестовые файлы."""
    work = data_dir / "work" / _SLUG / "files"
    work.mkdir(parents=True, exist_ok=True)
    _make_docx(work / "spec.docx")
    _make_xlsx(work / "vor.xlsx")
    _make_pdf(work / "scan.pdf")

    positions = [
        {
            "name": "Балка Б1",
            "sources": [{"file": "spec.docx", "table": 1, "row": 2, "snippet": "Балка Б1 10 т"}],
        },
        {
            "name": "Колонна К2",
            "sources": [{"file": "vor.xlsx", "sheet": "Лист1", "row": 2, "snippet": "Колонна К2 5 шт"}],
        },
        {
            "name": "Ферма Ф3",
            "sources": [{"file": "scan.pdf", "page": 1, "snippet": "Ферма Ф3"}],
        },
        {
            "name": "Позиция с двумя источниками",
            "sources": [
                {"file": "spec.docx", "table": 1, "row": 2, "snippet": "Источник 1"},
                {"file": "vor.xlsx", "sheet": "Лист1", "row": 2, "snippet": "Источник 2"},
            ],
        },
        {
            "name": "Позиция без файла",
            "sources": [{"file": "missing.docx", "snippet": "Текст из документа"}],
        },
        {
            "name": "Добавленная строка",
            "sources": [],
        },
    ]
    result = {"tender": _SLUG, "origin": "pipeline", "positions": positions}
    result_path = data_dir / "work" / _SLUG / "result.json"
    result_path.parent.mkdir(parents=True, exist_ok=True)
    result_path.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")


def _open_app(data_dir: Path) -> AppTest:
    """Запустить приложение и перейти на экран перечня для тестового тендера."""
    at = AppTest.from_file(
        Path(tender.ui.__file__).with_name("app.py"), default_timeout=30
    ).run()
    assert not at.exception
    at.button(key="screen-Перечень").click().run()
    assert not at.exception
    at.selectbox(key="slug").set_value(_SLUG).run()
    assert not at.exception
    return at


def _select_row(at: AppTest, number: int) -> AppTest:
    """Нажать на строку ``number`` в таблице перечня: открывается её окно."""
    at.session_state["positions-0"] = {
        "selection": {"rows": [], "columns": [], "cells": [[number, "Наименование"]]}
    }
    return at.run()


def test_docx_source_shows_table(data_dir: Path) -> None:
    """DOCX: таблица с нужной строкой отображается."""
    _write_result(data_dir)
    at = _open_app(data_dir)
    at = _select_row(at, 0)
    assert not at.exception
    assert len(at.dataframe) >= 1
    frame_text = str(at.dataframe[1].value)
    assert "Балка Б1" in frame_text


def test_xlsx_source(data_dir: Path) -> None:
    """XLSX: таблица отображается."""
    _write_result(data_dir)
    at = _open_app(data_dir)
    at = _select_row(at, 1)
    assert not at.exception


def test_pdf_source(data_dir: Path) -> None:
    """PDF: страница рендерится без исключения."""
    _write_result(data_dir)
    at = _open_app(data_dir)
    at = _select_row(at, 2)
    assert not at.exception


def test_two_sources_show_tabs(data_dir: Path) -> None:
    """Два источника: два таба."""
    _write_result(data_dir)
    at = _open_app(data_dir)
    at = _select_row(at, 3)
    assert not at.exception
    assert len(at.tabs) == 2


def test_missing_file_shows_warning(data_dir: Path) -> None:
    """Отсутствующий файл: предупреждение, без исключения."""
    _write_result(data_dir)
    at = _open_app(data_dir)
    at = _select_row(at, 4)
    assert not at.exception
    warnings = [str(w.value) for w in at.warning]
    assert any("Файл не найден" in w for w in warnings)


def test_no_sources_shows_info(data_dir: Path) -> None:
    """Позиция без источников: сообщение о ручной строке."""
    _write_result(data_dir)
    at = _open_app(data_dir)
    at = _select_row(at, 5)
    assert not at.exception
    infos = [str(i.value) for i in at.info]
    assert any("Источника нет" in w for w in infos)


def test_snippet_shown(data_dir: Path) -> None:
    """Виден исходный текст строки."""
    _write_result(data_dir)
    at = _open_app(data_dir)
    at = _select_row(at, 0)
    assert not at.exception
    blocks = [str(block.proto.body) for block in at.get("html")]
    assert any("ta-snippet" in block and "Балка Б1" in block for block in blocks)


def test_broken_docx_shows_warning(data_dir: Path) -> None:
    """Битый DOCX: предупреждение, без исключения."""
    _write_result(data_dir)
    broken = data_dir / "work" / _SLUG / "files" / "broken.docx"
    broken.write_bytes(b"zzz")
    result_path = data_dir / "work" / _SLUG / "result.json"
    result = json.loads(result_path.read_text(encoding="utf-8"))
    result["positions"].append({
        "name": "Битый файл",
        "sources": [{"file": "broken.docx", "table": 1, "row": 1, "snippet": "Тест"}],
    })
    result_path.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    at = _open_app(data_dir)
    at = _select_row(at, 6)
    assert not at.exception
    warnings = [str(w.value) for w in at.warning]
    assert any("Не удалось открыть документ" in w for w in warnings)


def test_sheet_title_not_shown(data_dir: Path) -> None:
    """sheet_title не отображается нигде на экране."""
    _write_result(data_dir)
    result_path = data_dir / "work" / _SLUG / "result.json"
    result = json.loads(result_path.read_text(encoding="utf-8"))
    result["positions"][0]["sources"][0]["sheet_title"] = "Фамилия"
    result_path.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    at = _open_app(data_dir)
    at = _select_row(at, 0)
    assert not at.exception
    elements = itertools.chain(at.markdown, at.caption, at.text, at.info, at.warning)
    full_text = " ".join(str(el.value) for el in elements)
    assert "Фамилия" not in full_text
