"""Экран «Документы»: новый тендер, состав, типы файлов, признак «устарел»."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

import tender.ui
from tender.config import work_dir
from tender.ingest.inventory import (
    DocType,
    DocumentRecord,
    Inventory,
    load_inventory,
    save_inventory,
)
from tender.ingest.overrides import load_overrides
from tender.jobs.queue import JobStatus, latest_status, submit, write_status
from tender.tender_files import raw_files, removed_files
from tender.ui.documents import TYPE_LABELS, _kind_option, include_all, set_relevant, set_type
from tender.trash import delete_tender, list_trash, restore_tender
from tender.used_documents import is_outdated, save_used

SLUG = "t"


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Пустой каталог данных."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    return tmp_path


@pytest.fixture
def tender_dir(data_dir: Path) -> Path:
    """Тендер с двумя файлами, описью и собранным перечнем."""
    raw = data_dir / "tenders" / SLUG / "raw"
    raw.mkdir(parents=True)
    records = []
    for name, doc_type in (("а.docx", DocType.UNKNOWN), ("б.xlsx", DocType.VOR)):
        (raw / name).write_bytes(name.encode())
        records.append(
            DocumentRecord(
                path=name,
                ext=Path(name).suffix,
                size=1,
                sha256=name,
                doc_type=doc_type,
                relevant=doc_type is DocType.VOR,
            )
        )
    work = work_dir(SLUG)
    work.mkdir(parents=True)
    save_inventory(
        Inventory(tender=SLUG, created_at=datetime.now(), documents=records),
        work / "inventory.json",
    )
    (work / "result.json").write_text("{}", encoding="utf-8")
    return raw.parent


def open_documents() -> AppTest:
    """Приложение на экране «Документы»."""
    at = AppTest.from_file(
        Path(tender.ui.__file__).with_name("app.py"), default_timeout=30
    ).run()
    at.button(key="screen-Документы").click().run()
    assert not at.exception
    return at


def html_text(at: AppTest) -> str:
    """Текст со своей разметкой."""
    return " ".join(str(item.proto.body) for item in at.get("html"))


def type_boxes(at: AppTest) -> list:
    """Списки «Что это» по порядку файлов."""
    return [box for box in at.selectbox if (box.key or "").startswith("doc-type-")]


def new_tender(title: str, files: list[tuple[str, bytes, str]]) -> AppTest:
    """Заполнить форму нового тендера и нажать «Проверить состав»."""
    at = open_documents()
    at.text_input(key="new-title").set_value(title)
    if files:
        at.file_uploader(key="new-files").set_value(files)
    at.button(key="new-submit").click().run()
    assert not at.exception
    return at


def test_new_tender_only_checks_composition(data_dir: Path) -> None:
    """Новый тендер сначала только проверяется, обработка сама не начинается."""
    at = new_tender("Щит", [("а.docx", b"1", "application/octet-stream")])
    slug = at.session_state["slug"]
    assert raw_files(slug) == ["а.docx"]
    status = latest_status(slug)
    assert status is not None and status.check_only and status.state == "queued"


@pytest.mark.parametrize(
    ("title", "files", "message"),
    [
        ("", [("а.docx", b"1", "application/octet-stream")], "Введите название тендера"),
        ("Щит", [], "Добавьте файлы тендера"),
    ],
)
def test_new_tender_needs_title_and_files(
    data_dir: Path, title: str, files: list[tuple[str, bytes, str]], message: str
) -> None:
    """Без названия или файлов тендер не создаётся."""
    at = new_tender(title, files)
    assert [error.value for error in at.error] == [message]
    assert not (data_dir / "tenders").exists()


def test_new_tender_rejects_broken_book(data_dir: Path) -> None:
    """Битая книга не создаёт тендер."""
    at = open_documents()
    at.text_input(key="new-title").set_value("Щит")
    at.file_uploader(key="new-files").set_value([("а.docx", b"1", "application/octet-stream")])
    at.file_uploader(key="new-book").set_value([("к.xlsx", b"1", "application/octet-stream")])
    at.button(key="new-submit").click().run()
    assert at.error
    assert not list((data_dir / "tenders").glob("*"))


def test_shows_missing_tech_part_and_unknown_file(tender_dir: Path) -> None:
    """Видно, чего не хватает и какой файл программа не поняла."""
    text = html_text(open_documents())
    assert "Не найдена техническая часть" in text
    assert "Проверьте файлы: 1" in text
    assert "Программа не поняла, что это" in text
    assert "Файлов: 2. Будет прочитано: 1." in text


def _add_section(name: str, **fields: object) -> None:
    """Дописать в опись раздел проекта."""
    path = work_dir(SLUG) / "inventory.json"
    inv = load_inventory(path)
    inv.documents.append(
        DocumentRecord(
            path=name, ext=Path(name).suffix, size=1, sha256=name,
            doc_type=DocType.PROJECT_SECTION, **fields,  # type: ignore[arg-type]
        )
    )
    save_inventory(inv, path)


def test_doubtful_file_can_be_checked(tender_dir: Path) -> None:
    """Проверенный файл уходит из блока, а перечень не становится устаревшим."""
    save_used(SLUG)
    at = open_documents()
    at.button(key="doubt-checked-0").click().run()
    assert not at.exception
    assert "Проверьте файлы" not in html_text(at)
    assert not is_outdated(SLUG)
    assert load_overrides(work_dir(SLUG) / "inventory.overrides.json")["а.docx"].checked


def test_doubtful_section_can_be_read_whole(tender_dir: Path) -> None:
    """Раздел без найденных таблиц показан полным названием и читается по кнопке."""
    _add_section("100-ПД-КР.pdf", section="structures", jobs_only=True, relevant=True, pages=4, scan_pages=[1, 2, 3])
    at = open_documents()
    text = html_text(at)
    assert "Проверьте файлы: 2" in text and "Текст не читается" in text
    assert "Ищем только работы и машины" in text
    assert type_boxes(at)[2].value == "structures"
    assert "Конструктивные решения" in type_boxes(at)[2].options

    at.button(key="doubt-read-1").click().run()
    assert not at.exception
    record = load_inventory(work_dir(SLUG) / "inventory.json").documents[2]
    assert record.doc_type is DocType.SPEC_DRAWING and record.section == "structures" and not record.jobs_only
    assert "Проверьте файлы: 1" in html_text(at)


def test_section_can_be_chosen(tender_dir: Path) -> None:
    """Раздел с оборудованием читается, раздел без него нет."""
    at = open_documents()
    type_boxes(at)[0].set_value("heating").run()
    assert not at.exception
    record = load_inventory(work_dir(SLUG) / "inventory.json").documents[0]
    assert record.section == "heating" and record.relevant and record.doc_type is DocType.SPEC_DRAWING
    type_boxes(at)[0].set_value("environment").run()
    record = load_inventory(work_dir(SLUG) / "inventory.json").documents[0]
    assert record.section == "environment" and not record.relevant
    assert "Проверьте файлы" not in html_text(at)


def test_type_change_marks_list_outdated(tender_dir: Path) -> None:
    """Смена типа сохраняется сразу, а перечень помечается устаревшим до обработки."""
    at = open_documents()
    assert at.button(key="job-rerun")
    type_boxes(at)[0].set_value(DocType.TECH_PART).run()
    assert not at.exception

    record = load_inventory(work_dir(SLUG) / "inventory.json").documents[0]
    assert record.doc_type is DocType.TECH_PART and record.relevant
    text = html_text(at)
    assert "перечень устарел" in text
    assert "Не найдена техническая часть" not in text

    at.button(key="job-start").click().run()
    assert not at.exception
    status = latest_status(SLUG)
    assert status is not None and not status.check_only


def test_returning_the_type_clears_the_mark(tender_dir: Path) -> None:
    """Если вернуть всё как было, перечень снова не устаревший."""
    set_relevant(SLUG, "б.xlsx", False)
    assert is_outdated(SLUG)
    set_relevant(SLUG, "б.xlsx", True)
    assert not is_outdated(SLUG)


def test_relevance_keeps_the_type(tender_dir: Path) -> None:
    """Галочка «Учитывать» не сбрасывает заданный тип."""
    set_type(SLUG, "а.docx", DocType.TECH_PART)
    set_relevant(SLUG, "а.docx", False)
    override = load_overrides(work_dir(SLUG) / "inventory.overrides.json")["а.docx"]
    assert (override.doc_type, override.relevant) == (DocType.TECH_PART, False)


def test_new_result_is_not_outdated(tender_dir: Path) -> None:
    """Перечень, собранный заново, соответствует документам."""
    set_type(SLUG, "а.docx", DocType.TECH_PART)
    (work_dir(SLUG) / "result.json").write_text('{"a": 1}', encoding="utf-8")
    assert not is_outdated(SLUG)
    save_used(SLUG)
    assert not is_outdated(SLUG)


def test_remove_and_restore_file(tender_dir: Path) -> None:
    """«Убрать» и «Вернуть» меняют набор файлов и запускают проверку состава."""
    at = open_documents()
    at.button(key="danger-remove-1").click().run()
    assert not at.exception
    assert raw_files(SLUG) == ["а.docx"] and removed_files(SLUG) == ["б.xlsx"]
    status = latest_status(SLUG)
    assert status is not None and status.check_only

    write_status(status.model_copy(update={"state": "done"}))
    at = open_documents()
    at.button(key="file-restore-0").click().run()
    assert not at.exception
    assert raw_files(SLUG) == ["а.docx", "б.xlsx"]


@pytest.mark.parametrize("action", ["type", "relevant", "remove", "start"])
def test_deleted_tender_is_not_recreated(tender_dir: Path, action: str) -> None:
    """Тендер удалили в другой вкладке: действия в этой ничего не создают."""
    at = open_documents()
    if action == "start":
        at.button(key="job-rerun").click().run()
    delete_tender(SLUG)
    if action == "type":
        type_boxes(at)[0].set_value(DocType.VOR).run()
    elif action == "relevant":
        at.checkbox[1].uncheck().run()
    elif action == "remove":
        at.button(key="danger-remove-0").click().run()
    else:
        at.button(key="rerun-confirm").click().run()
    assert not at.exception
    assert any("Тендер удалён" in error.value for error in at.error)
    assert not work_dir(SLUG).exists()
    assert restore_tender(list_trash()[0].name) == SLUG


def test_fields_follow_their_file(tender_dir: Path) -> None:
    """Когда файл исчезает из описи, поля остальных не показывают его значения."""
    at = open_documents()
    assert [box.value for box in type_boxes(at)] == [DocType.UNKNOWN, DocType.VOR]

    path = work_dir(SLUG) / "inventory.json"
    inv = load_inventory(path)
    del inv.documents[0]
    save_inventory(inv, path)
    at.run()
    assert not at.exception
    assert [box.value for box in type_boxes(at)] == [DocType.VOR]
    assert [box.value for box in at.checkbox] == [True]


def test_add_files(tender_dir: Path) -> None:
    """Файлы добавляются к готовому тендеру."""
    at = open_documents()
    at.file_uploader(key=f"add-files-{SLUG}-0").set_value(
        [("в.docx", b"3", "application/octet-stream")]
    ).run()
    at.button(key="add-files").click().run()
    assert not at.exception
    assert "в.docx" in raw_files(SLUG)


def test_nothing_changes_while_processing(tender_dir: Path) -> None:
    """Пока идёт обработка, документы менять нельзя."""
    submit(SLUG)
    at = open_documents()
    assert at.button(key="danger-remove-0").disabled
    assert type_boxes(at)[0].disabled
    assert at.button(key="job-rerun").disabled


def test_failed_check_can_be_repeated(tender_dir: Path) -> None:
    """После сбоя проверки видна причина и кнопка «Проверить состав»."""
    write_status(JobStatus(id="1", slug=SLUG, state="error", steps=["ingest"], error="сбой"))
    at = open_documents()
    assert "сбой" in [error.value for error in at.error]
    at.button(key="check-start").click().run()
    assert not at.exception
    status = latest_status(SLUG)
    assert status is not None and status.id != "1" and status.check_only


def test_menu_closes_new_tender(tender_dir: Path) -> None:
    """Пункт меню возвращает от формы нового тендера к выбранному."""
    at = AppTest.from_file(
        Path(tender.ui.__file__).with_name("app.py"), default_timeout=30
    ).run()
    at.button(key="new-tender").click().run()
    assert at.button(key="new-submit")
    at.button(key="screen-Документы").click().run()
    assert not at.exception
    assert at.button(key="job-rerun")


def test_kinds_are_found_by_typing() -> None:
    """В списке типов поиск идёт по вхождению, а «ё» заменена: печатают обычно «е»."""
    labels = [_kind_option(kind.value) for kind in TYPE_LABELS]
    assert "Ведомость объемов работ" in labels
    assert not any("ё" in label for label in labels)


def test_all_files_can_be_added(tender_dir: Path) -> None:
    """«Добавить все» включает каждый читаемый файл, кроме копий и книги расчёта."""
    _add_section("в.pdf", section="structures")
    path = work_dir(SLUG) / "inventory.json"
    inv = load_inventory(path)
    for name, doc_type, copy in (
        ("копия.docx", DocType.UNKNOWN, "а.docx"),
        ("книга.xlsx", DocType.ANSWER_BOOK, None),
        ("чертёж.dwg", DocType.UNKNOWN, None),
        ("смета.xlsx", DocType.ESTIMATE, None),
    ):
        inv.documents.append(
            DocumentRecord(
                path=name, ext=Path(name).suffix, size=1, sha256=name, doc_type=doc_type,
                duplicate_of=copy, duplicate_reason="same_hash" if copy else None,
            )
        )
    save_inventory(inv, path)

    at = open_documents()
    at.button(key="files-include").click().run()
    assert not load_overrides(work_dir(SLUG) / "inventory.overrides.json")
    at.button(key="files-yes").click().run()
    assert not at.exception

    found = {item.path: item for item in load_inventory(path).documents}
    assert {name for name, item in found.items() if item.relevant} == {"а.docx", "б.xlsx", "в.pdf", "смета.xlsx"}
    assert found["а.docx"].doc_type is DocType.SPEC_DRAWING
    assert found["в.pdf"].doc_type is DocType.SPEC_DRAWING and found["в.pdf"].section == "structures"
    assert found["смета.xlsx"].doc_type is DocType.ESTIMATE
    assert is_outdated(SLUG)
    assert at.button(key="files-include").disabled


def test_choices_can_be_forgotten(tender_dir: Path) -> None:
    """«Вернуть в исходное состояние» стирает выбор и заново проверяет состав, файлы не трогает."""
    assert open_documents().button(key="files-forget").disabled
    set_type(SLUG, "а.docx", DocType.TECH_PART)
    include_all(SLUG)
    at = open_documents()
    at.button(key="files-forget").click().run()
    at.button(key="files-yes").click().run()
    assert not at.exception
    assert load_overrides(work_dir(SLUG) / "inventory.overrides.json") == {}
    assert raw_files(SLUG) == ["а.docx", "б.xlsx"]
    status = latest_status(SLUG)
    assert status is not None and status.check_only
    assert at.button(key="files-include").disabled


def test_open_old_inventory_warns_without_rebuilding(tender_dir: Path) -> None:
    path = work_dir(SLUG) / "inventory.json"
    before = path.read_bytes()
    at = open_documents()
    assert "другой версии" in html_text(at)
    assert path.read_bytes() == before
    assert latest_status(SLUG) is None


@pytest.mark.parametrize("action", ["include", "exclude", "type", "section", "whole", "checked"])
def test_stale_document_choice(tender_dir: Path, action: str) -> None:
    if action == "exclude":
        set_type(SLUG, "а.docx", DocType.TECH_PART)
    at = open_documents()
    work = work_dir(SLUG)
    path = work / "inventory.json"
    inv = load_inventory(path)
    inv.documents[0].sha256 = "replacement"
    save_inventory(inv, path)
    choices = work / "inventory.overrides.json"
    before = choices.read_bytes() if choices.exists() else None
    if action in ("include", "exclude"):
        at.checkbox[0].set_value(action == "include").run()
    elif action in ("whole", "checked"):
        key = "doubt-read-0" if action == "whole" else "doubt-checked-0"
        at.button(key=key).click().run()
    else:
        type_boxes(at)[0].set_value("heating" if action == "section" else DocType.TECH_PART).run()
    assert not at.exception
    assert (choices.read_bytes() if choices.exists() else None) == before
    assert load_inventory(path) == inv
    assert any("обновите страницу" in message.value.lower() for message in at.error)


def test_check_can_resume_pending_publication(tender_dir: Path) -> None:
    work = work_dir(SLUG)
    (work / ".ingest-pending").mkdir()
    at = open_documents()
    assert any("описи не завершено" in e.value for e in at.error)
    at.button(key="check-start").click().run()
    assert not at.exception
    assert latest_status(SLUG).check_only
    assert not (work / "used_documents.json").exists()
