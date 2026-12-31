"""Импорт одной вымышленной папки. Никаких внешних данных, модели и OCR."""

import errno
import fcntl
import io
import multiprocessing
import os
import shutil
import signal
import subprocess
import sys
import unicodedata
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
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


_NFD_CALC = unicodedata.normalize("NFD", "Расчёты")


@pytest.mark.parametrize("name", [_NFD_CALC, f"  {_NFD_CALC.upper()}  ", "Расчёты", "Расчеты"])
def test_calculation_folder_normalization_is_only_for_matching(source, name):
    original = unicodedata.normalize("NFD", "счёт.xlsx")
    _book(source / name / original, 91)
    _book(source / "Расчёты копия" / "другая.xlsx", 12)
    before = _files(source)
    result = import_tender_folder(source)
    assert result.gold_ready and result.selected == Path(original)
    assert load_positions(gold_dir() / "primer.json").positions[0].quantity == 91
    assert _files(source) == before
    assert load_folder_import(result.slug) == result


@pytest.mark.parametrize("other", ["Расчеты", "Расчёты"])
def test_ambiguous_nfd_calculation_folder(source, other):
    _book(source / other / "лист.xlsx", 12)
    _book(source / _NFD_CALC / "лист.xlsx", 91)
    before = _files(source)
    with pytest.raises(ValueError, match="Неоднозначный"):
        import_tender_folder(source)
    assert _files(source) == before
    _no_import()


def test_nfd_calculation_folder_cannot_be_a_link(source):
    outside = _book(source.parent / "other" / "лист.xlsx", 91)
    (source / _NFD_CALC).symlink_to(outside.parent)
    with pytest.raises(ValueError, match="ссылкой"):
        import_tender_folder(source)
    _no_import()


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


def _writer(pipe, role, source, out, store):
    """Отдельный процесс. Сообщаем о настоящем конфликте flock без ожиданий по таймеру."""
    if store is not None:
        os.environ["TENDER_DATA_DIR"] = str(store)
    from tender import cli

    flock = fcntl.flock

    def observe(fd, operation):
        if operation == fcntl.LOCK_EX:
            try:
                return flock(fd, operation | fcntl.LOCK_NB)
            except BlockingIOError:
                pipe.send("blocked")
        return flock(fd, operation)

    fcntl.flock = observe
    if role == "cli":
        save = cli.save_positions

        def write(path, positions):
            pipe.send("writing")
            assert pipe.recv() == "write"
            save(path, positions)

        cli.save_positions = write
        args = ["gold", "--book", str(source.parent / "manual.xlsx"), "--tender", "primer"]
        if out is not None:
            args.extend(["--out", out])
        pipe.send(("cli", cli.main(args)))
        return

    rename = Path.rename

    def publish(path, target):
        pipe.send("linked")
        if pipe.recv() == "fail":
            raise OSError(errno.EIO, "rename failed")
        return rename(path, target)

    Path.rename = publish
    if role == "rollback":
        unlink = Path.unlink

        def pause_before_unlink(path, *args, **kwargs):
            if path == gold_dir() / "primer.json":
                # Условие отката, включая проверку SHA-256, уже выполнено.
                pipe.send("checked")
                assert pipe.recv() == "unlink"
            return unlink(path, *args, **kwargs)

        Path.unlink = pause_before_unlink
    try:
        result = import_tender_folder(source)
    except KeyboardInterrupt:
        pipe.send("interrupted")
    except ValueError as error:
        pipe.send(str(error))
    else:
        pipe.send(("import", result.gold_ready))


@contextmanager
def _process(role, source, out=None, *, store=None):
    ctx = multiprocessing.get_context("spawn")
    parent, child = ctx.Pipe()
    process = ctx.Process(target=_writer, args=(child, role, source, out, store))
    process.start()
    child.close()
    try:
        yield process, parent
        process.join(timeout=15)
        assert process.exitcode == 0
    finally:
        parent.close()
        if process.is_alive():
            process.kill()
            process.join(timeout=5)


def _event(pipe):
    assert pipe.poll(15), "Процесс не ответил"
    return pipe.recv()


def _reference_quantity():
    return load_positions(gold_dir() / "primer.json").positions[0].quantity


@pytest.mark.parametrize("outcome, output, external", [
    ("commit", "default", False), ("commit", "explicit", False), ("commit", "alias", False),
    ("interrupt", "explicit", False), ("interrupt", "default", False), ("fail", "relative", False),
    ("commit", "explicit", True), ("commit", "relative", True), ("commit", "alias", True),
    ("interrupt", "explicit", True), ("fail", "relative", True),
    ("rollback", "explicit", True), ("rollback", "file_link", True),
])
def test_gold_waits_for_import_publication(source, outcome, output, external):
    _book(source / "Расчеты" / "лист.xlsx", 27)
    _book(source.parent / "manual.xlsx", 95)
    gold = gold_dir() / "primer.json"
    other = source.parent / "other-store" if external else None
    if other:
        other.mkdir()
    role = "rollback" if outcome == "rollback" else "import"
    with _process(role, source) as (importer, first):
        assert _event(first) == "linked"
        assert _reference_quantity() == 27 and not list_tenders()
        if outcome == "rollback":
            first.send("fail")
            assert _event(first) == "checked"
        if output == "file_link":
            alias = source.parent / "reference"
            alias.symlink_to(gold.relative_to(source.parent))
            out = str(alias)
        elif output == "alias":
            alias = source.parent / "alias"
            alias.symlink_to(gold.parent)
            out = str(alias / gold.name)
        else:
            out = {"default": None, "explicit": str(gold), "relative": os.path.relpath(gold)}[output]
        with _process("cli", source, out, store=other) as (_, second):
            assert _event(second) == "blocked"
            assert _reference_quantity() == 27
            if outcome == "interrupt":
                os.kill(importer.pid, signal.SIGINT)
                assert _event(first) == "interrupted"
            else:
                first.send("unlink" if outcome == "rollback" else outcome)
                status = _event(first)
                if outcome == "commit":
                    assert status == ("import", True)
                else:
                    assert "rename failed" in status

            # CLI уже держит блокировку. Проверяем итог импорта до ручной записи.
            assert _event(second) == "writing"
            if outcome == "commit":
                assert _reference_quantity() == 27
                assert raw_files("primer") == ["схема.dwg"]
            else:
                assert not gold.exists() and not list_tenders()
            second.send("write")
            assert _event(second) == ("cli", 0)

    assert _reference_quantity() == 95
    if other:
        assert not list(other.iterdir())
    if outcome == "commit":
        report = load_folder_import("primer")
        assert not report.gold_ready and report.warnings
        assert report.books[0].rows[0].position.quantity == 27
    else:
        assert not list(tenders_dir().iterdir())


@pytest.mark.parametrize("external", [False, True])
def test_gold_writes_first_and_import_preserves_it(source, external):
    _book(source / "Расчеты" / "лист.xlsx", 27)
    _book(source.parent / "manual.xlsx", 95)
    out = str(gold_dir() / "primer.json") if external else None
    other = source.parent / "other-store" if external else None
    with _process("cli", source, out, store=other) as (_, first):
        assert _event(first) == "writing"
        with _process("import", source) as (_, second):
            assert _event(second) == "blocked"
            first.send("write")
            assert _event(first) == ("cli", 0)
            assert "уже занято" in _event(second)
    assert _reference_quantity() == 95 and not list_tenders()
    if other:
        assert not other.exists()


def test_separate_gold_output_preserves_import(source, monkeypatch):
    from tender import cli

    _book(source / "Расчеты" / "лист.xlsx", 27)
    result = import_tender_folder(source)
    manual = _book(source.parent / "manual.xlsx", 95)
    out = source.parent / "separate" / "gold.json"
    read = cli.load_gold

    def read_unlocked(*args):
        fd = os.open(data_dir(), os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(fd)
        return read(*args)

    monkeypatch.setattr(cli, "load_gold", read_unlocked)
    assert cli.main(["gold", "--book", str(manual), "--tender", "primer", "--out", str(out)]) == 0
    assert load_positions(out).positions[0].quantity == 95
    assert _reference_quantity() == 27 and load_folder_import("primer") == result


def test_rollback_preserves_changed_contents_of_same_inode(source, monkeypatch):
    from tender.gold import load_gold
    from tender.schema import save_positions

    _book(source / "Расчеты" / "лист.xlsx", 27)
    manual = _book(source.parent / "manual.xlsx", 95)

    def overwrite_then_fail(path, target):
        gold = gold_dir() / "primer.json"
        save_positions(gold, load_gold(manual, "primer"))
        assert gold.samefile(path.parent / "gold.json")
        raise OSError(errno.EIO, "rename failed")

    monkeypatch.setattr(Path, "rename", overwrite_then_fail)
    with pytest.raises(ValueError, match="rename failed"):
        import_tender_folder(source)
    assert _reference_quantity() == 95 and not list_tenders()


def test_crossed_gold_exports_only_lock_the_destination(source):
    a, b = data_dir(), source.parent / "other-store"
    other_source = source.parent / "second" / "Пример"
    _book(source.parent / "manual.xlsx", 27)
    _book(other_source.parent / "manual.xlsx", 95)
    target_a, target_b = (store / "gold" / "primer.json" for store in (a, b))
    # Оба процесса должны дойти до записи одновременно, пока ни один не отпустил блокировку.
    with _process("cli", source, str(target_b), store=a) as (_, first):
        assert _event(first) == "writing"
        with _process("cli", other_source, str(target_a), store=b) as (_, second):
            assert _event(second) == "writing"
            second.send("write")
            first.send("write")
            assert _event(second) == _event(first) == ("cli", 0)
    assert load_positions(target_a).positions[0].quantity == 95
    assert load_positions(target_b).positions[0].quantity == 27


def test_nested_export_reuses_same_store_and_refuses_second_lock(source, monkeypatch):
    from tender import cli
    from tender.storage_lock import storage_lock

    manual = _book(source.parent / "manual.xlsx", 95)
    args = ["gold", "--book", str(manual), "--tender", "primer"]
    root = data_dir()
    root.mkdir()
    alias = source.parent / "alias"
    alias.symlink_to(root)
    other = source.parent / "other-store"
    other.mkdir()
    monkeypatch.setenv("TENDER_DATA_DIR", str(alias))
    with storage_lock():
        monkeypatch.setattr(fcntl, "flock", lambda *_: pytest.fail("Повторный захват блокировки"))
        assert cli.main(args) == 0
        assert cli.main([*args, "--out", str(other / "gold" / "primer.json")]) == 1
        assert _reference_quantity() == 95 and not list(other.iterdir())


@pytest.mark.parametrize("unavailable", [False, True])
def test_standalone_export_needs_no_local_store(source, monkeypatch, unavailable):
    from tender import cli

    local = source.parent / "local"
    if unavailable:
        local.write_bytes(b"not a directory")
    monkeypatch.setenv("TENDER_DATA_DIR", str(local / "data"))
    manual = _book(source.parent / "manual.xlsx", 95)
    out = source.parent / "export" / "result.json"
    assert cli.main(["gold", "--book", str(manual), "--tender", "primer", "--out", str(out)]) == 0
    assert load_positions(out).positions[0].quantity == 95
    if unavailable:
        assert local.read_bytes() == b"not a directory"
    else:
        assert not local.exists()


def test_export_to_another_hard_link_does_not_change_publishing_reference(source):
    _book(source / "Расчеты" / "лист.xlsx", 27)
    _book(source.parent / "manual.xlsx", 95)
    gold = gold_dir() / "primer.json"
    alias = source.parent / "copy.json"
    with _process("import", source) as (_, first):
        assert _event(first) == "linked"
        os.link(gold, alias)
        with _process("cli", source, str(alias), store=source.parent / "other-store") as (_, second):
            assert _event(second) == "writing"
            second.send("write")
            assert _event(second) == ("cli", 0)
        assert _reference_quantity() == 27
        assert load_positions(alias).positions[0].quantity == 95
        assert not alias.samefile(gold)
        first.send("commit")
        assert _event(first) == ("import", True)
    assert load_folder_import("primer").gold_ready
