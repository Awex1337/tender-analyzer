"""Импорт одной вымышленной папки. Никаких внешних данных, модели и OCR."""

import errno
import io
import os
import shutil
import subprocess
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import openpyxl
import pytest
from docx import Document

from tender import folder_files, folder_import
from tender.book_comparison import Change, Relation
from tender.books import comparison_books
from tender.config import data_dir, gold_dir, work_dir
from tender.folder_import import import_tender_folder, load_folder_import
from tender.ingest.inventory import load_inventory
from tender.ingest.names import shorten_name
from tender.ingest.overrides import OVERRIDES_NAME
from tender.ingest.pipeline import inventory_warning
from tender.jobs.queue import submit
from tender.jobs.runner import run_job
from tender.schema import load_positions
from tender.tender_files import add_documents, raw_files, replace_book
from tender.trash import delete_tender, list_trash, restore_tender
from tender.workspace import create_tender, list_tenders, tenders_dir


@pytest.fixture
def source(tmp_path, monkeypatch):
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path / "store"))
    folder = tmp_path / "Пример"
    docs = folder / "Документы с площадки"
    docs.mkdir(parents=True)
    (docs / "схема.dwg").write_bytes(b"sample")
    return folder


def _book(path, quantity=37, *, name="Зажим", price=5, sheet="Мат"):
    path.parent.mkdir(parents=True, exist_ok=True)
    book = openpyxl.Workbook()
    book.active.title = sheet
    book.active.append([None, 1, name, "шт", quantity, None, None, None, price])
    book.save(path)
    return path


def _files(folder):
    return {p.relative_to(folder): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def _no_import():
    assert not list_tenders()
    assert not _files(data_dir())
    assert not list(tenders_dir().glob("*"))


def test_import_and_restore_without_originals(source):
    docs = source / "Документы с площадки"
    docs.rename(source / "  ДоКУменты  с   ПЛОЩАДКИ ")
    docs = source / "  ДоКУменты  с   ПЛОЩАДКИ "
    for name in ("А", "Б"):
        _book(docs / name / "лист.xlsx", name="Крепление")
    with zipfile.ZipFile(docs / "архив.zip", "w") as archive:
        archive.writestr("вложение.txt", b"unopened")
    _book(source / "ТКП" / "лист.xlsx", 19)
    _book(source / "Расчеты 2" / "лист.xlsx", 77)
    _book(source / "лист.xlsx", 92)
    (source / "другое").symlink_to(docs)
    calc = source / "  РаСчЁты "
    book = _book(calc / "А" / "лист.xlsx")
    (calc / "~$лист.xlsx").touch()
    (docs / "Thumbs.db").touch()
    (docs / ".cache").mkdir()
    (docs / ".cache" / "чужой.txt").touch()
    original = _files(source)
    result = import_tender_folder(source)
    assert _files(source) == original
    assert result.slug == "primer" and result.gold_ready
    assert result.documents == 4 and len(result.service) == 3
    assert result.selected == Path("А/лист.xlsx")
    folder = tenders_dir() / result.slug
    assert str(source) not in (folder / "folder-import.json").read_text()
    assert not work_dir(result.slug).exists()
    assert _files(folder / "raw") == {
        p: (docs / p).read_bytes() for p in map(Path, [
            "схема.dwg", "А/лист.xlsx", "Б/лист.xlsx", "архив.zip",
        ])
    }
    assert _files(folder / "calculations") == {result.selected: book.read_bytes()}
    assert comparison_books(result.slug) == [folder / book.name]
    assert len({p.stat().st_ino for p in (book, folder / book.name,
               folder / "calculations" / result.selected)}) == 3
    gold = gold_dir() / "primer.json"
    assert load_positions(gold).positions[0].quantity == 37
    before = _files(folder), gold.read_bytes()
    book.write_bytes(b"changed")
    shutil.rmtree(source)
    assert load_folder_import(result.slug) == result
    delete_tender(result.slug)
    assert not folder.exists() and not gold.exists()
    assert restore_tender(list_trash()[0].name) == result.slug
    assert (_files(folder), gold.read_bytes()) == before
    assert load_folder_import(result.slug) == result


def test_equal_versions_and_exact_duplicates(source):
    calc = source / "Расчеты"
    a = _book(calc / "А" / "итог.xlsx")
    b = _book(calc / "Б" / "итог.xlsx", price=9)
    c = calc / "копия.xlsx"
    shutil.copyfile(b, c)
    result = import_tender_folder(source)
    paths = tuple(p.relative_to(calc) for p in (a, b, c))
    assert result.gold_ready and result.selected == paths[0]
    assert result.copies == (paths[1:],) and result.groups == (paths,)
    assert all(p.matches == ((1, 1),) for p in result.pairs)
    assert "равнозначны" in result.reasons[0]
    assert _files(tenders_dir() / result.slug / "calculations") == _files(calc)
    assert load_folder_import(result.slug) == result


def test_differences_survive_restart_and_source_removal(source):
    calc = source / "расчёты"
    for version, qty in enumerate((16, 0)):
        _book(calc / str(version) / "версия.xlsx", qty)
    result = import_tender_folder(source)
    shutil.rmtree(source)
    saved = load_folder_import(result.slug)
    assert saved == result and saved.selected is None and not saved.gold_ready
    assert list_tenders()[0].has_gold is False and len(saved.options) == 2
    pair, = saved.pairs
    assert pair.relation == Relation.SAME_ITEMS
    diff, = pair.differences
    assert diff.changes == (Change.QUANTITY,) and diff.left == diff.right == (1,)
    assert (pair.left, pair.right) == saved.options
    assert [b.rows[0].position.quantity for b in saved.books] == [16, 0]
    assert saved.books[1].sheets[0].warnings
    assert saved.books[1].rows[0].position.sources[0].sheet == "Мат"
    # Можно воспользоваться штатной заменой без доступа к исходной папке.
    path = tenders_dir() / saved.slug / "calculations" / saved.options[0]
    with path.open("rb") as stream:
        replace_book(saved.slug, path.name, stream)
    assert load_positions(gold_dir() / "primer.json").positions[0].quantity == 16
    assert load_folder_import(saved.slug).books == saved.books


@pytest.mark.parametrize("kind", ["missing", "empty", "auxiliary", "mixed", "broken", "xls",
                                 "archive", "possible", "only_bad"])
def test_selection_protections(source, kind):
    calc = source / "Расчеты"
    if kind != "missing":
        calc.mkdir()
    if kind in {"mixed", "broken", "archive", "possible"}:
        _book(calc / "a.xlsm")
    if kind in {"mixed", "auxiliary"}:
        _book(calc / "b.xlsx", sheet="Справка")
    if kind in {"only_bad", "broken"}:
        (calc / "b.xlsx").write_bytes(b"broken")
    if kind == "xls":
        (calc / "b.xls").write_bytes(b"unsupported")
    if kind == "archive":
        with zipfile.ZipFile(calc / "b.ZIP", "w") as archive:
            archive.write(calc / "a.xlsm", "другая.xlsm")
    if kind == "possible":
        _book(calc / "b.xlsx", sheet="Материалы")
    result = import_tender_folder(source)
    assert result.reasons and raw_files(result.slug) == ["схема.dwg"]
    assert result.gold_ready == list_tenders()[0].has_gold == (kind == "mixed")
    assert _files(tenders_dir() / result.slug / "calculations") == _files(calc)
    if kind in {"missing", "empty"}:
        assert not result.books
        assert ("Нет папки" if kind == "missing" else "нет файлов") in result.reasons[0]
    else:
        assert result.books[-1].exclusion
        assert result.books[-1].auxiliary == (kind in {"mixed", "auxiliary"})
    if kind == "archive":
        assert "архива" in result.warnings[0] and len(result.books) == 2
    if kind == "possible":
        assert result.books[-1].possible_materials
    assert load_folder_import(result.slug) == result


@pytest.mark.parametrize("kind", ["missing", "empty", "service", "zero", "ambiguous_docs",
                                  "ambiguous_calc", "shortening_collision"])
def test_invalid_layout(source, kind):
    docs = source / "Документы с площадки"
    (docs / "схема.dwg").unlink()
    if kind == "missing":
        docs.rename(source / "Документы с площадки старые")
    if kind == "service":
        (docs / "~$книга.xlsx").write_bytes(b"ignored")
    if kind == "zero":
        (docs / "пустой.docx").touch()
    if kind.startswith("ambiguous"):
        (docs / "файл").write_bytes(b"one")
        if kind == "ambiguous_docs":
            (source / " документы  С площадки").mkdir()
        else:
            (source / "расчёты").mkdir()
            (source / "Расчеты").mkdir()
    if kind == "shortening_collision":
        name = "я" * 123 + ".txt"
        for path in (docs / name, docs / shorten_name(name)):
            path.write_bytes(b"two")
    with pytest.raises(ValueError, match="Неоднозначный" if kind.startswith("ambiguous") else None):
        import_tender_folder(source)
    _no_import()


@pytest.mark.parametrize("kind", ["root", "docs", "calc", "child", "hardlink", "fifo", "target"])
def test_links_and_special_files(source, kind):
    docs = source / "Документы с площадки"
    outside = source.parent / "other"
    outside.mkdir()
    secret = outside / "secret"
    secret.write_bytes(b"unchanged")
    if kind == "root":
        alias = source.parent / "alias"
        alias.symlink_to(source)
        source = alias
    elif kind == "docs":
        shutil.rmtree(docs)
        docs.symlink_to(outside)
    elif kind == "calc":
        (source / "Расчеты").symlink_to(outside)
    elif kind == "child":
        (docs / "link").symlink_to(secret)
    elif kind == "hardlink":
        os.link(secret, docs / "link")
    elif kind == "fifo":
        os.mkfifo(docs / "pipe")
    else:
        data_dir().mkdir()
        tenders_dir().symlink_to(outside)
    with pytest.raises(ValueError, match="ссылк|Ссылк|специальный"):
        import_tender_folder(source)
    assert _files(outside) == {Path("secret"): b"unchanged"}
    assert not list_tenders()


@pytest.mark.parametrize("nested", [True, False])
def test_overlap_refused_before_creating_data_directory(source, monkeypatch, nested):
    monkeypatch.setenv("TENDER_DATA_DIR", str(source / "new" if nested else source.parent))
    before = _files(source)
    with pytest.raises(ValueError, match="вложены"):
        import_tender_folder(source)
    assert _files(source) == before and not (source / "new").exists()


@pytest.mark.parametrize("kind", ["same_size", "added", "removed", "link"])
def test_stale_saved_calculations(source, kind):
    _book(source / "Расчеты" / "а.xlsx")
    _book(source / "Расчеты" / "б.xlsx")
    result = import_tender_folder(source)
    file = tenders_dir() / result.slug / "calculations" / "б.xlsx"
    if kind == "same_size":
        data = file.read_bytes()
        file.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
    elif kind == "added":
        (file.parent / "новая.xls").touch()
    else:
        file.unlink()
        if kind == "link":
            file.symlink_to(source / "Расчеты" / file.name)
    with pytest.raises(ValueError, match="копиях|изменились"):
        load_folder_import(result.slug)


def test_manual_operations_and_no_overwrite(source):
    book = _book(source / "Расчеты" / "итог.xlsx")
    slug = create_tender("Пример", [("схема.pdf", io.BytesIO(b"old"))],
                         (book.name, io.BytesIO(book.read_bytes())))
    assert load_folder_import(slug) is None
    work_dir(slug).mkdir(parents=True)
    for name in (OVERRIDES_NAME, "edits.json", "result.json"):
        (work_dir(slug) / name).write_text("{}")
    before = _files(data_dir())
    with pytest.raises(ValueError, match="уже занято"):
        import_tender_folder(source)
    assert _files(data_dir()) == before
    delete_tender(slug)
    before = _files(data_dir())
    with pytest.raises(ValueError, match="уже занято"):
        import_tender_folder(source)
    assert _files(data_dir()) == before
    restore_tender(list_trash()[0].name)
    assert (work_dir(slug) / OVERRIDES_NAME).read_text() == "{}"
    result = import_tender_folder(source, title="Другой")
    assert add_documents(result.slug, [("лист.txt", io.BytesIO(b"new"))]) == ["лист.txt"]
    new = _book(book, 18)
    replace_book(result.slug, new.name, io.BytesIO(new.read_bytes()))
    assert load_positions(gold_dir() / "drugoy.json").positions[0].quantity == 18
    saved = load_folder_import(result.slug)
    assert not saved.gold_ready and saved.warnings
    assert saved.books == result.books


@pytest.mark.parametrize("where", ["work", "gold"])
def test_orphan_data_reserves_slug(source, where):
    path = work_dir("primer") / OVERRIDES_NAME if where == "work" else gold_dir() / "primer.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"old")
    with pytest.raises(ValueError, match="уже занято"):
        import_tender_folder(source)
    assert _files(data_dir()) == {path.relative_to(data_dir()): b"old"}


@pytest.mark.parametrize("failure", ["disk", "access", "read", "interrupt", "changed",
                                     "new_file", "gold_write", "gold_publish", "rename"])
def test_failure_never_publishes_partial_tender(source, monkeypatch, failure):
    _book(source / "Расчеты" / "версия.xlsx")
    docs = source / "Документы с площадки"
    original = folder_files._copy_file

    def fail(*args, **kwargs):
        raise OSError(errno.ENOSPC, "disk full")

    def copy(src, name, info, dst, saved):
        if failure == "access":
            raise PermissionError(errno.EACCES, "denied")
        digest = original(src, name, info, dst, saved)
        if failure == "changed":
            (docs / "схема.dwg").write_bytes(b"edited")
        if failure == "new_file":
            (docs / "новый").touch()
        if saved.endswith(".xlsx"):
            if failure == "disk":
                fail()
            if failure == "read":
                raise OSError(errno.EIO, "read")
            if failure == "interrupt":
                raise KeyboardInterrupt
        return digest

    monkeypatch.setattr(folder_files, "_copy_file", copy)
    if failure == "gold_write":
        monkeypatch.setattr(folder_import, "save_positions", fail)
    if failure == "gold_publish":
        monkeypatch.setattr(os, "link", fail)
    if failure == "rename":
        monkeypatch.setattr(Path, "rename", fail)
    with pytest.raises(KeyboardInterrupt if failure == "interrupt" else ValueError,
                       match="места" if failure == "disk" else None):
        import_tender_folder(source)
    _no_import()


def test_simultaneous_imports_only_one_wins(source, monkeypatch):
    book = _book(source / "Расчеты" / "версия.xlsx")
    other = source.parent / "второй"
    shutil.copytree(source, other)
    (other / "Документы с площадки" / "схема.dwg").write_bytes(b"other")
    _book(other / "Расчеты" / book.name, 99)
    ready = Barrier(2, timeout=10)
    publish = folder_import._publish

    def race(*args):
        assert not list_tenders()
        ready.wait()
        return publish(*args)

    def attempt(root):
        try:
            return import_tender_folder(root, "Пример")
        except ValueError as exc:
            assert "занято" in str(exc)
            return None

    monkeypatch.setattr(folder_import, "_publish", race)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(attempt, (source, other)))
    winner, = [r for r in results if r]
    assert load_folder_import(winner.slug) == winner
    assert len(list_tenders()) == 1
    raw = (tenders_dir() / winner.slug / "raw" / "схема.dwg").read_bytes()
    assert load_positions(gold_dir() / "primer.json").positions[0].quantity == {
        b"sample": 37, b"other": 99,
    }[raw]


def test_real_pipeline_only_uses_platform_documents(source):
    docs = source / "Документы с площадки"
    doc = Document()
    table = doc.add_table(rows=2, cols=3)
    for row, values in enumerate([("Наименование", "Ед. изм.", "Кол-во"),
                                  ("Кабель ВВГнг 3х4", "м", "120")]):
        for col, value in enumerate(values):
            table.cell(row, col).text = value
    doc.save(docs / "Техническая часть.docx")

    def forbidden(*args):
        pytest.fail("Модель и OCR отключены")

    results = []
    for n, quantity in enumerate((9857, 6481, None)):
        calc = source / "Расчеты"
        _book(calc / "смета.xlsx", quantity or 1717, name="Уникальный регулятор")
        if quantity is None:
            _book(calc / "другая.xlsx", 7001, name="Уникальный регулятор")
        result = import_tender_folder(source, title=f"Тест {n}")
        slug = result.slug
        assert result.gold_ready == (quantity is not None)
        if quantity:
            gold, = load_positions(gold_dir() / f"{slug}.json").positions
            assert gold.name == "Уникальный регулятор" and gold.quantity == quantity
        job = submit(slug, no_llm=True, no_ocr=True)
        status = run_job(job.id, forbidden, forbidden)
        assert status.state == "done" and status.llm_calls == 0
        work = work_dir(slug)
        inv = load_inventory(work / "inventory.json")
        assert inventory_warning(inv, tenders_dir() / slug / "raw", work) is None
        assert {d.path for d in inv.documents} == {"Техническая часть.docx", "схема.dwg"}
        assert _files(work / "files") == _files(docs)
        for filename in ("positions.json", "result.json"):
            positions = load_positions(work / filename).positions
            assert [(p.name, p.quantity) for p in positions] == [("Кабель ВВГнг 3х4", 120)]
        results.append(positions)
    assert results[0] == results[1] == results[2]


def test_replaced_by_symlink_during_open(source, monkeypatch):
    original = folder_files._copy_file
    outside = source.parent / "outside"
    outside.write_bytes(b"sample")

    def swap(src, name, *args):
        path = src.path / name
        path.unlink()
        path.symlink_to(outside)
        return original(src, name, *args)

    monkeypatch.setattr(folder_files, "_copy_file", swap)
    with pytest.raises(ValueError):
        import_tender_folder(source)
    _no_import()


def test_calculation_changed_after_comparison(source, monkeypatch):
    _book(source / "Расчеты" / "версия.xlsx")
    compare = folder_import.compare_books

    def change(paths):
        report = compare(paths)
        _book(report.selected.path, 200)
        return report

    monkeypatch.setattr(folder_import, "compare_books", change)
    with pytest.raises(ValueError, match="изменилась"):
        import_tender_folder(source)
    _no_import()


@pytest.mark.parametrize("conflict", [True, False])
def test_interrupted_gold_commit_or_foreign_gold(source, monkeypatch, conflict):
    _book(source / "Расчеты" / "версия.xlsx")
    link = os.link

    def interrupted(staged, reference):
        if conflict:
            reference.write_bytes(b"foreign")
        link(staged, reference)
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "link", interrupted)
    with pytest.raises(ValueError if conflict else KeyboardInterrupt):
        import_tender_folder(source)
    if conflict:
        assert _files(data_dir()) == {Path("gold/primer.json"): b"foreign"}
        assert not list_tenders()
    else:
        _no_import()


def test_abrupt_exit_before_directory_rename_reserves_name(source):
    _book(source / "Расчеты" / "итог.xlsx")
    # Аварийный выход без finally в отдельном процессе. Источник и хранилище
    # остаются внутри временной папки этого теста.
    code = """
import os
import sys
from pathlib import Path
from tender.folder_import import import_tender_folder

Path.rename = lambda self, target: os._exit(17)
import_tender_folder(sys.argv[1])
"""
    process = subprocess.run(
        [sys.executable, "-B", "-c", code, str(source)], timeout=30,
        env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")},
    )
    assert process.returncode == 17
    assert not list_tenders() and not (tenders_dir() / "primer").exists()
    assert load_positions(gold_dir() / "primer.json").positions[0].quantity == 37
    before = _files(data_dir())
    with pytest.raises(ValueError, match="занято"):
        import_tender_folder(source)
    assert _files(data_dir()) == before
