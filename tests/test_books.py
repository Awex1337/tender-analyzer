"""Поиск книг сметчика среди файлов тендера."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from record_helpers import make_book

from tender.books import check_book, find_books, is_book, old_books


@pytest.fixture
def tender(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Папка тендера ``t`` с книгами рядом с ``raw``, внутри него и в архиве."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    folder = tmp_path / "tenders" / "t"
    files = tmp_path / "work" / "t" / "files"
    book = make_book(folder / "Расчет.xlsx")
    make_book(folder / "raw" / "Том" / "Книга.xlsx", name="Лоток")
    make_book(folder / "raw" / "Ведомость.xlsx", ("Материалы",))
    (folder / "raw" / "битая.xlsx").write_bytes(b"zzz")
    (folder / "Старая.xls").write_bytes(b"1")
    (folder / "~$Расчет.xlsx").write_bytes(b"1")
    make_book(files / "арх__unpacked" / "Третья.xlsx", name="Муфта")
    shutil.copy(book, files / "Расчет.xlsx")
    return folder


def test_find_books(tender: Path) -> None:
    """Книги находятся по листу, одинаковые показываются один раз."""
    files = tender.parents[1] / "work" / "t" / "files"
    assert find_books("t") == [
        tender / "Расчет.xlsx",
        tender / "raw" / "Том" / "Книга.xlsx",
        files / "арх__unpacked" / "Третья.xlsx",
    ]
    assert old_books("t") == [tender / "Старая.xls"]
    assert find_books("нет") == []
    assert old_books("нет") == []


def test_broken_file_never_raises(tender: Path) -> None:
    """Битый или отсутствующий файл — не книга, а причина объясняется."""
    broken = tender / "raw" / "битая.xlsx"
    assert is_book(tender / "Расчет.xlsx")
    assert not is_book(broken)
    assert not is_book(tender / "нет.xlsx")
    assert check_book(tender / "Расчет.xlsx", "t") is None
    assert "не найден" in (check_book(tender / "raw" / "Ведомость.xlsx", "t") or "")
    assert check_book(broken, "t")
