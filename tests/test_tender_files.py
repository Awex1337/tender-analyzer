"""Документы готового тендера: добавить, убрать, вернуть, заменить книгу."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest

from tender.config import work_dir
from tender.ingest.inventory import DocType
from tender.ingest.overrides import OVERRIDES_NAME, DocOverride, load_overrides, save_overrides
from tender.ingest.pipeline import build_inventory
from tender.tender_files import (
    add_documents,
    raw_files,
    remove_document,
    removed_files,
    replace_book,
    restore_document,
)

SLUG = "t"


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Папка тендера с одним файлом."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    path = tmp_path / "tenders" / SLUG
    (path / "raw").mkdir(parents=True)
    (path / "raw" / "а.txt").write_bytes(b"1")
    return path


def zip_bytes(files: dict[str, bytes]) -> bytes:
    """Архив с файлами в памяти."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def inventory_paths(folder: Path) -> list[str]:
    """Пути описи, собранной заново."""
    inv = build_inventory(folder / "raw", work_dir(SLUG), SLUG)
    return [record.path for record in inv.documents]


def test_add_skips_same_and_keeps_both_different(folder: Path) -> None:
    """Такой же файл не дублируется, другой с тем же именем не затирает прежний."""
    assert add_documents(SLUG, [("а.txt", io.BytesIO(b"1"))]) == []
    assert add_documents(SLUG, [("а.txt", io.BytesIO(b"2"))]) == ["а (2).txt"]
    assert (folder / "raw" / "а.txt").read_bytes() == b"1"
    assert raw_files(SLUG) == ["а (2).txt", "а.txt"]


def test_add_keeps_subfolders(folder: Path) -> None:
    """Подпапки сохраняются, временных папок не остаётся."""
    add_documents(SLUG, [("П/1/б.txt", io.BytesIO(b"2")), ("П/2/в.txt", io.BytesIO(b"3"))])
    assert raw_files(SLUG) == ["1/б.txt", "2/в.txt", "а.txt"]
    assert [path.name for path in folder.iterdir()] == ["raw"]


def test_add_requires_files(folder: Path) -> None:
    """Пустой выбор — ошибка."""
    with pytest.raises(ValueError, match="Выберите файлы"):
        add_documents(SLUG, [])


def test_remove_and_restore(folder: Path) -> None:
    """Убранный файл уходит из ``raw`` вместе со своей правкой и возвращается."""
    overrides = work_dir(SLUG) / OVERRIDES_NAME
    save_overrides(overrides, {"а.txt": DocOverride(doc_type=DocType.VOR)})
    assert remove_document(SLUG, "а.txt") == "а.txt"
    assert raw_files(SLUG) == [] and removed_files(SLUG) == ["а.txt"]
    assert load_overrides(overrides) == {}
    restore_document(SLUG, "а.txt")
    assert raw_files(SLUG) == ["а.txt"] and removed_files(SLUG) == []
    assert load_overrides(overrides) == {"а.txt": DocOverride(doc_type=DocType.VOR)}


def test_type_follows_file_when_name_is_taken(folder: Path) -> None:
    """Пока файл был убран, его имя заняли: тип возвращается к нему, а не к соседу."""
    overrides = work_dir(SLUG) / OVERRIDES_NAME
    save_overrides(overrides, {"а.txt": DocOverride(relevant=False)})
    remove_document(SLUG, "а.txt")
    add_documents(SLUG, [("а.txt", io.BytesIO(b"2"))])
    restore_document(SLUG, "а.txt")
    assert (folder / "raw" / "а (2).txt").read_bytes() == b"1"
    assert load_overrides(overrides) == {"а (2).txt": DocOverride(relevant=False)}


def test_two_removed_files_with_one_name_keep_their_types(folder: Path) -> None:
    """Два убранных файла с одним именем не путают типы."""
    overrides = work_dir(SLUG) / OVERRIDES_NAME
    save_overrides(overrides, {"а.txt": DocOverride(doc_type=DocType.VOR)})
    remove_document(SLUG, "а.txt")
    add_documents(SLUG, [("а.txt", io.BytesIO(b"2"))])
    save_overrides(overrides, {"а.txt": DocOverride(doc_type=DocType.ESTIMATE)})
    second = remove_document(SLUG, "а.txt")
    restore_document(SLUG, second)
    assert (folder / "raw" / "а.txt").read_bytes() == b"2"
    assert load_overrides(overrides) == {"а.txt": DocOverride(doc_type=DocType.ESTIMATE)}


def test_remove_unknown_file(folder: Path) -> None:
    """Файла нет — ошибка, ничего не меняется."""
    with pytest.raises(ValueError, match="не найден"):
        remove_document(SLUG, "../а.txt")
    assert raw_files(SLUG) == ["а.txt"]


def test_remove_one_file_from_nested_archive(folder: Path) -> None:
    """Из архива убирается один файл, остальные остаются под прежними путями."""
    inner = zip_bytes({"в.txt": b"3", "г.txt": b"4"})
    (folder / "raw" / "том.zip").write_bytes(zip_bytes({"б.txt": b"2", "внутри.zip": inner}))
    before = inventory_paths(folder)
    path = "том__unpacked/внутри__unpacked/в.txt"
    assert path in before

    remove_document(SLUG, path)

    archives = {"том.zip", "том__unpacked/внутри.zip"}
    assert set(inventory_paths(folder)) == set(before) - {path} - archives
    assert (folder / "removed-archives" / "том.zip").is_file()


def test_broken_book_keeps_everything(folder: Path) -> None:
    """Битая книга не заменяет прежнюю."""
    with pytest.raises(ValueError, match="не удалось прочитать книгу"):
        replace_book(SLUG, "книга.xlsx", io.BytesIO(b"1"))
    assert [path.name for path in folder.iterdir()] == ["raw"]


def test_replace_book_keeps_old_one(folder: Path, tmp_path: Path) -> None:
    """Новая книга занимает место прежней, прежняя остаётся в отдельной папке."""
    import openpyxl

    from tender.config import gold_dir

    def book(name: str) -> io.BytesIO:
        workbook = openpyxl.Workbook()
        sheet = workbook.active
        sheet.title = "Мат"
        sheet.append([None, 1, name, "шт", 2])
        stream = io.BytesIO()
        workbook.save(stream)
        return stream

    replace_book(SLUG, "книга.xlsx", book("Щит"))
    first = (gold_dir() / f"{SLUG}.json").read_text(encoding="utf-8")
    replace_book(SLUG, "книга.xlsx", book("Шкаф"))
    second = (gold_dir() / f"{SLUG}.json").read_text(encoding="utf-8")

    assert "Щит" in first and "Шкаф" in second
    assert (folder / "книга.xlsx").is_file()
    kept = [path.name for path in (folder / "old-books").rglob("*") if path.is_file()]
    assert "книга.xlsx" in kept and f"{SLUG}.json" in kept
