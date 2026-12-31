"""Локальный импорт и выбор расчёта на вымышленных книгах."""

import io
import json
import os
import shutil
import sys
from pathlib import Path
from subprocess import CompletedProcess

import openpyxl
import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from tender import book_choice, folder_files, folder_import
from tender.book_choice import book_state, choose_book
from tender.config import gold_dir, work_dir
from tender.folder_import import import_tender_folder, preview_folder
from tender.jobs.queue import latest_status, submit
from tender.schema import load_positions
from tender.tender_files import raw_files, replace_book
from tender.trash import delete_tender, list_trash, restore_tender
from tender.ui import local_folder
from tender.ui.book_rows import comparison_rows
from tender.ui.launch import APP_PATH, streamlit_command
from tender.workspace import list_tenders, tenders_dir


@pytest.fixture
def source(tmp_path, monkeypatch):
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path / "store"))
    root = tmp_path / "Пример"
    docs = root / "Документы с площадки"
    docs.mkdir(parents=True)
    (docs / "схема.txt").write_text("abc")
    (root / "ТКП").mkdir()
    (root / "ТКП" / "другое").write_text("xyz")
    return root


def book(root, name, *rows, price=15):
    path = root / "Расчёты" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = openpyxl.Workbook()
    wb.active.title = "Мат"
    for i, (title, qty) in enumerate(rows, 1):
        wb.active.append([None, i, title, "шт", qty, None, None, None, price])
    wb.save(path)
    return path


def versions(root):
    book(root, "А/проект.xlsx", ("Реле", 0), ("Шина", 4), ("Щит", 1))
    book(root, "Б/проект.xlsx", ("Реле", 8), ("Шина", "?"), ("Щит", 1), ("Ввод", 3))


def app():
    return AppTest.from_file(APP_PATH, default_timeout=20).run()


def click(at, key):
    at.button(key=key).click().run()
    assert not at.exception
    return at


@pytest.fixture
def local(source, monkeypatch):
    monkeypatch.setattr(local_folder, "local_mode", lambda: True)
    monkeypatch.setattr("tender.ui.calculations.local_mode", lambda: True)
    monkeypatch.setattr("tender.ui.documents.local_mode", lambda: True)
    monkeypatch.setattr(local_folder, "pick_folder", lambda: source)
    return source


def test_only_local_launcher_can_pick(source, monkeypatch):
    monkeypatch.setattr(sys, "argv", streamlit_command(8501, True, network=True))
    monkeypatch.setattr(st, "get_option", lambda k: "127.0.0.1")
    with pytest.raises(ValueError, match="локальном"):
        local_folder.pick_folder()
    monkeypatch.setattr(sys, "argv", streamlit_command(8501, True))
    monkeypatch.setattr(st, "get_option", lambda k: "0.0.0.0")
    assert not local_folder.local_mode()
    monkeypatch.setattr(st, "get_option", lambda k: "127.0.0.1")

    def picker(args, **kwargs):
        assert args[0] == "/usr/bin/zenity" and "--directory" in args
        assert not kwargs.get("shell")
        return CompletedProcess(args, 0, os.fsencode(source) + b"\n")

    monkeypatch.setattr(local_folder.subprocess, "run", picker)
    assert local_folder.pick_folder() == source


def test_network_no_local_import_or_choice(source):
    versions(source)
    import_tender_folder(source)
    at = click(app(), "open-primer")
    assert "choose-primer" not in [b.key for b in at.button]
    click(at, "screen-Тендеры")
    click(at, "new-tender")
    assert "folder-pick" not in [b.key for b in at.button]
    assert at.button(key="new-submit")


def test_preview_cancel_and_manual(local, monkeypatch):
    book(local, "А.xlsx", ("Реле", 1))
    at = click(app(), "new-tender")
    click(at, "folder-pick")
    assert at.text_input(key="folder-title").value == local.name
    assert not list_tenders() and not gold_dir().exists()

    def unexpected(*args):
        pytest.fail("Повторное чтение книг")

    monkeypatch.setattr(folder_import, "compare_books", unexpected)
    at.text_input(key="folder-title").set_value("Запас").run()
    click(at, "folder-cancel")
    assert not list_tenders() and "folder-preview" not in at.session_state
    click(at, "new-tender")
    at.segmented_control(key="new-mode").set_value("Добавить документы вручную").run()
    assert at.button(key="new-submit")


@pytest.mark.parametrize("kind", ["none", "one", "same", "broken"])
def test_preview_and_confirm(local, kind):
    if kind != "none":
        book(local, "А.xlsx", ("Кран", 2))
    if kind == "same":
        book(local, "Б.xlsx", ("Кран", 2), price=22)
    if kind == "broken":
        for name in ("Б.xlsx", "В.xls"):
            (local / "Расчёты" / name).write_bytes(b"bad")
    at = click(click(app(), "new-tender"), "folder-pick")
    at.text_input(key="folder-title").set_value("Другой").run()
    click(at, "folder-import")
    assert at.session_state["slug"] == "drugoy" and not at.error
    assert at.button(key="check-start") and latest_status("drugoy") is None
    state = book_state("drugoy")
    assert state.ready == (kind in ("one", "same"))
    assert not state.manual and raw_files("drugoy") == ["схема.txt"]
    if kind == "same":
        assert state.report.groups == ((Path("А.xlsx"), Path("Б.xlsx")),)
    if kind == "broken":
        assert len(state.report.options) == 1
        for bad in ("Б.xlsx", "В.xls"):
            with pytest.raises(ValueError, match="не подходит"):
                choose_book("drugoy", Path(bad), state.revision)


@pytest.mark.parametrize("change", ["document", "book", "new", "missing"])
def test_stale_preview(source, change):
    path = book(source, "А.xlsx", ("Кран", 2))
    preview = preview_folder(source)
    if change == "document":
        (source / "Документы с площадки" / "схема.txt").write_text("def")
    elif change == "book":
        book(source, "А.xlsx", ("Кран", 5))
    elif change == "new":
        book(source, "Б.xlsx", ("Шина", 4))
    else:
        path.unlink()
    with pytest.raises(ValueError, match="изменились"):
        import_tender_folder(source, preview=preview)
    assert not list_tenders() and not gold_dir().exists()


def test_preview_never_copies_documents(source, monkeypatch):
    monkeypatch.setattr(folder_files, "_copy_file", lambda *a: pytest.fail("Копирование"))
    assert preview_folder(source).report.documents == 1
    (source / "Расчёты").mkdir()
    (source / "Расчеты").mkdir()
    with pytest.raises(ValueError, match="Неоднозначный"):
        preview_folder(source)
    (source / "Документы с площадки").rename(source / "прочее")
    (source / "Расчеты").rmdir()
    with pytest.raises(ValueError, match="Нет папки"):
        preview_folder(source)


def test_differences_sources_and_two_tabs(local):
    versions(local)
    report = import_tender_folder(local)
    shutil.rmtree(local)
    first, other = click(app(), "open-primer"), click(app(), "open-primer")
    data = first.dataframe[0].value.set_index("Наименование")
    a, b = map(str, report.options)
    assert data.loc["Реле", a] == "0" and data.loc["Реле", b] == "8"
    assert data.loc["Шина", b] == "Неизвестно" and data.loc["Ввод", a] == "Отсутствует"
    assert data.loc["Реле", "Единица"] == "шт" and "Щит" not in data.index
    assert "Мат, строка 1" in data.loc["Реле", f"Источник · {a}"]
    assert "?" in data.loc["Шина", f"Подробности · {b}"]
    first.toggle(key="diff-primer").set_value(False).run()
    assert len(first.dataframe[0].value) == 4
    click(first, "later-primer")
    assert not first.dataframe and not book_state("primer").ready
    next(b for b in first.button if b.label == "Вернуться к сравнению").click().run()
    click(first, "choose-primer")
    assert book_state("primer").current == report.options[0]
    click(other, "choose-primer")
    assert "другой вкладке" in other.error[0].value
    assert book_state("primer").ready and not (tenders_dir() / "primer" / "old-books").exists()


def test_ambiguous_repeats_are_not_paired(source):
    for name, count in (("А.xlsx", 1), ("Б.xlsx", 4)):
        book(source, name, ("Ввод", count), ("Ввод", count + 1))
    report = preview_folder(source).report
    rows = comparison_rows(report.pairs[0], *report.books, True)
    assert len(rows) == 4
    assert all("Нет пары" in r.values() and "неоднозначно" in r["Сравнение"] for r in rows)


def test_replacement_history_restore_and_stale_tabs(source):
    versions(source)
    result = import_tender_folder(source)
    slug = result.slug
    original = tenders_dir() / slug
    report = (original / "folder-import.json").read_bytes()
    a, b = result.options
    empty = book_state(slug)
    choose_book(slug, a, empty.revision)
    first = book_state(slug)
    gold = gold_dir() / "primer.json"
    initial = gold.read_bytes()
    choose_book(slug, b, first.revision)
    current = book_state(slug)
    assert current.ready and current.manual and current.current == b
    assert load_positions(gold).positions[0].quantity == 8
    assert any(p.read_bytes() == initial for p in (original / "old-books").rglob(gold.name))
    assert (original / "folder-import.json").read_bytes() == report
    with pytest.raises(ValueError, match="другой вкладке"):
        choose_book(slug, a, first.revision)
    with pytest.raises(ValueError, match="другой вкладке"):
        replace_book(slug, a.name, io.BytesIO(), expected=first.revision)
    with pytest.raises(ValueError, match="уже занято"):
        import_tender_folder(source)
    delete_tender(slug)
    with pytest.raises(ValueError, match="удалён"):
        choose_book(slug, a, current.revision)
    restore_tender(list_trash()[0].name)
    assert book_state(slug).ready and book_state(slug).current == b


@pytest.mark.parametrize("what", ["gold", "active", "copy", "deleted"])
def test_changed_choice(source, what):
    versions(source)
    result = import_tender_folder(source)
    a, b = result.options
    choose_book(result.slug, a, book_state(result.slug).revision)
    before = book_state(result.slug)
    folder = tenders_dir() / result.slug
    if what == "deleted":
        (folder / "calculations" / a).unlink()
    elif what == "copy":
        (folder / "calculations" / a).write_bytes(b"changed")
    elif what == "active":
        (folder / a.name).write_bytes(b"changed")
    else:
        (gold_dir() / "primer.json").write_text("{}")
    with pytest.raises(ValueError):
        choose_book(result.slug, b, before.revision)
    if what in ("deleted", "copy"):
        with pytest.raises(ValueError, match="изменились"):
            book_state(result.slug, before)
    else:
        assert book_state(result.slug, before).warning


def test_failed_replacement_preserves_everything(source, monkeypatch):
    versions(source)
    result = import_tender_folder(source)
    a, b = result.options
    slug = result.slug
    choose_book(slug, a, book_state(slug).revision)
    work_dir(slug).mkdir(parents=True)
    for name in ("edits.json", "result.json"):
        (work_dir(slug) / name).write_text("{}")
    folder = tenders_dir() / slug
    before = {p: p.read_bytes() for p in folder.parent.parent.rglob("*") if p.is_file()}
    real = os.replace

    def fail(src, dst):
        if dst == folder / "book-choice.json" and src.parent.name.startswith(".book-"):
            raise OSError("failure")
        real(src, dst)

    monkeypatch.setattr(book_choice.os, "replace", fail)
    with pytest.raises(OSError):
        choose_book(slug, b, book_state(slug).revision)
    assert all(p.read_bytes() == data for p, data in before.items())
    assert book_state(slug).ready
    submit(slug, ["ingest"])
    with pytest.raises(ValueError, match="обработки"):
        choose_book(slug, b, book_state(slug).revision)


def test_reopen_saved_view_and_automatic_recommendation(local):
    book(local, "А.xlsx", ("Реле", 2))
    book(local, "Б.xlsx", ("Реле", 2), price=31)
    report = import_tender_folder(local)
    assert report.selected == Path("А.xlsx")
    choose_book("primer", Path("Б.xlsx"), book_state("primer").revision)
    at = click(app(), "open-primer")
    key = at.query_params["view"]
    import_tender_folder(local, "Новый")
    reopened = AppTest.from_file(APP_PATH, default_timeout=20)
    reopened.query_params["view"] = key
    reopened.run()
    assert reopened.session_state["slug"] == "primer"
    assert not reopened.exception
    state = book_state("primer")
    assert state.current == Path("Б.xlsx") and state.manual and state.ready
    assert state.report.selected == Path("А.xlsx")


def test_upload_after_auto_choice_keeps_initial_report(source):
    book(source, "А.xlsx", ("Реле", 2))
    report = import_tender_folder(source)
    replacement = book(source, "Смена.xlsx", ("Реле", 6))
    original = book_state(report.slug)
    replace_book(report.slug, replacement.name, io.BytesIO(replacement.read_bytes()),
                 expected=original.revision)
    state = book_state(report.slug)
    assert state.ready and state.uploaded and state.manual
    assert state.report.selected == report.selected
    assert state.current == Path(replacement.name)
    choose_book(report.slug, report.selected, state.revision)
    assert book_state(report.slug).manual and not book_state(report.slug).uploaded


def test_quality_requires_recalculation_after_replacement(local):
    from tender.schema import PositionList, save_positions

    versions(local)
    report = import_tender_folder(local)
    a, b = report.options
    choose_book("primer", a, book_state("primer").revision)
    save_positions(work_dir("primer") / "result.json",
                   PositionList(tender="primer", origin="pipeline"))
    at = click(app(), "screen-Качество")
    click(at, "quality-run")
    choose_book("primer", b, book_state("primer").revision)
    at.run()
    assert any("заново" in i.value for i in at.info)
    (gold_dir() / "primer.json").write_text("{}")
    click(at, "quality-run")
    assert at.warning and "quality-run" not in [btn.key for btn in at.button]


@pytest.mark.parametrize("replacing", [False, True])
def test_fast_confirmation_requires_the_displayed_book(local, replacing):
    book(local, "Вторая.xlsx", ("Реле", 72))
    book(local, "Первая.xlsx", ("Реле", 3))
    if replacing:
        book(local, "Третья.xlsx", ("Реле", 15))
    report = import_tender_folder(local)
    slug = report.slug
    if replacing:
        choose_book(slug, Path("Третья.xlsx"), book_state(slug).revision)
    folder = tenders_dir() / slug
    choice = folder / "book-choice.json"
    gold = gold_dir() / f"{slug}.json"
    at = click(app(), "open-primer")
    if replacing:
        next(b for b in at.button if b.label == "Изменить выбранный расчёт").click().run()
    before = {p: p.read_bytes() for p in (choice, gold) if p.exists()}
    # Обе перемены попадают в один запуск. Кнопка ещё относится к предыдущей книге.
    selector = at.selectbox(key="reference-book-primer")
    assert selector.value == Path("Вторая.xlsx")
    target = Path("Первая.xlsx")
    selector.set_value(target)
    click(at, "choose-primer")
    assert "подтвердите ещё раз" in at.error[0].value
    assert {p: p.read_bytes() for p in (choice, gold) if p.exists()} == before
    assert not (folder / "old-books").exists()
    assert at.selectbox(key="reference-book-primer").value == target

    click(at, "choose-primer")
    assert not at.error
    reopened = click(app(), "open-primer")
    assert any("Первая.xlsx" in t.value and "актуален" in t.value for t in reopened.text)
    record = json.loads(choice.read_bytes())
    assert record["source"] == record["name"] == target.name
    assert (folder / target).read_bytes() == (folder / "calculations" / target).read_bytes()
    item, = load_positions(gold).positions
    assert item.quantity == 3 and item.sources[0].file == target.name
    if replacing:
        for path, data in before.items():
            copy, = (folder / "old-books").rglob(path.name)
            assert copy.read_bytes() == data


def test_retry_after_fast_switch_respects_another_tabs_replacement(local):
    for name, quantity in (("А.xlsx", 4), ("Б.xlsx", 8), ("В.xlsx", 12)):
        book(local, name, ("Реле", quantity))
    report = import_tender_folder(local)
    slug = report.slug
    a, b, c = report.options
    choose_book(slug, c, book_state(slug).revision)
    first, other = (click(app(), f"open-{slug}") for _ in range(2))
    for tab in (first, other):
        next(btn for btn in tab.button if btn.label == "Изменить выбранный расчёт").click().run()

    first.selectbox(key=f"reference-book-{slug}").set_value(b)
    click(first, f"choose-{slug}")
    assert "подтвердите ещё раз" in first.error[0].value
    assert book_state(slug).current == c

    # Пока первая вкладка ждёт повторного подтверждения, другая заменяет эталон.
    click(other, f"choose-{slug}")
    assert book_state(slug).current == a
    click(first, f"choose-{slug}")
    assert "другой вкладке" in first.error[0].value
    folder = tenders_dir() / slug
    assert json.loads((folder / "book-choice.json").read_bytes())["source"] == str(a)
    assert load_positions(gold_dir() / f"{slug}.json").positions[0].quantity == 4
    backup, = (folder / "old-books").iterdir()
    assert (backup / c).read_bytes() == (folder / "calculations" / c).read_bytes()
    assert load_positions(backup / "gold" / f"{slug}.json").positions[0].quantity == 12


@pytest.mark.parametrize("longer", ["А.xlsx", "В.xlsx"])
def test_comparison_names_with_reverse_selection(local, longer):
    for name in ("А.xlsx", "В.xlsx"):
        extra = [("Клемма", 2)] if name == longer else []
        book(local, name, ("Реле", 3), *extra)
    book(local, "Я.xlsx", ("Реле", 5))
    import_tender_folder(local)
    at = click(app(), "open-primer")
    at.selectbox(key="left-primer").set_value(Path("В.xlsx")).run()
    assert not at.exception
    shorter = "В.xlsx" if longer == "А.xlsx" else "А.xlsx"
    assert f"«{longer}» полностью включает перечень «{shorter}»" in [t.value for t in at.text]
    assert at.dataframe[0].value["Сравнение"].tolist() == [f"Есть только в «{longer}»"]


def test_uploaded_namesake_distinct_from_import(local):
    original = book(local, "Смета.xlsx", ("Реле", 3))
    import_tender_folder(local)
    upload = book(local, original.name, ("Реле", 75))
    at = click(app(), "open-primer")
    at.file_uploader(key="book-primer-0").upload(upload.name, upload.read_bytes()).run()
    assert any("из папки тендера" in t.value and "новый загружаемый файл" in t.value
               for t in at.text)
    click(at, "book-save")
    at = click(app(), "open-primer")
    next(b for b in at.button if b.label == "Изменить выбранный расчёт").click().run()
    assert any("«Смета.xlsx» (загружена отдельно) на «Смета.xlsx» из папки" in t.value
               for t in at.text)
    gold = gold_dir() / "primer.json"
    assert load_positions(gold).positions[0].quantity == 75
    click(at, "choose-primer")
    assert load_positions(gold).positions[0].quantity == 3


def test_no_usable_book_in_preview(local):
    calc = local / "Расчёты"
    calc.mkdir()
    (calc / "Лист.xlsx").write_bytes(b"broken")
    at = click(click(app(), "new-tender"), "folder-pick")
    assert any("без эталона" in t.value and "другую книгу" in t.value for t in at.info)
    assert not any("выбрать эталон" in t.value for t in at.info)
    click(at, "folder-import")
    assert "choose-primer" not in [b.key for b in at.button]
