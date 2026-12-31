"""Экран «Документы»: новый тендер, состав пакета, типы файлов и книга.

Тип и участие файла сохраняются сразу в ``inventory.overrides.json`` и в опись,
но перечень меняет только новая обработка: до неё экран показывает, что
перечень устарел.
"""

from __future__ import annotations

import hashlib
import html
from collections.abc import Callable
from pathlib import PurePosixPath
from typing import Any

import streamlit as st

from tender.book_choice import BookState
from tender.composition import Composition, FileCheck, check_composition
from tender.config import data_dir, gold_dir, work_dir
from tender.extract.run import is_supported
from tender.ingest.pipeline import UNVERIFIED, inventory_warning
from tender.ingest.inventory import INGEST_PENDING, DocType, Inventory, load_inventory, save_inventory
from tender.ingest.overrides import (
    OVERRIDES_NAME,
    DocOverride,
    apply_overrides,
    load_overrides,
    save_overrides,
    source_hashes,
    whole_type,
)
from tender.ingest.sections import ESTIMATE_KEY, SECTIONS, Search, section_label
from tender.jobs.queue import JobStatus, latest_status, submit
from tender.review import source_place
from tender.storage_lock import storage_lock
from tender.tender_files import (
    add_documents,
    raw_files,
    remove_document,
    removed_files,
    replace_book,
    restore_document,
)
from tender.ui import calculations
from tender.ui.file_view import file_button, view_place
from tender.ui.local_folder import folder_draft, local_mode
from tender.ui.places import Place, close_place, current_place, go_back, take_new
from tender.ui.progress import start_button, worker_warning
from tender.ui.rows import matches
from tender.ui.search import search_box
from tender.ui.state import DOCUMENTS, files_search_key, go, is_draft, set_error
from tender.ui.style import muted, note_box, page_title
from tender.used_documents import is_outdated, remember_used
from tender.workspace import create_tender, list_tenders, rename_tender, require_tender

__all__ = [
    "TYPE_LABELS",
    "forget_choices",
    "include_all",
    "mark_checked",
    "read_whole",
    "render",
    "set_relevant",
    "set_section",
    "set_type",
]

_INVENTORY_NAME = "inventory.json"

# Счётчик, который входит в ключи виджетов: после изменения они создаются заново.
_VERSION_KEY = "documents-no"

# Русские названия типов документов пакета тендера.
TYPE_LABELS: dict[DocType, str] = {
    DocType.VOR: "Ведомость объёмов работ",
    DocType.TECH_PART: "Техническая часть, техническое задание",
    DocType.SPEC_DRAWING: "Спецификация, чертёж",
    DocType.QUESTIONNAIRE: "Опросный лист, задание заводу",
    DocType.ESTIMATE: "Смета",
    DocType.PNR_PROGRAM: "Программа пусконаладочных работ",
    DocType.PROCUREMENT: "Закупочная документация",
    DocType.PROJECT_SECTION: "Раздел проекта",
    DocType.REFERENCE: "Справочный документ",
    DocType.ANSWER_BOOK: "Книга расчёта",
    DocType.ARCHIVE: "Архив",
    DocType.UNKNOWN: "Не определён",
}

# Разделы, которые можно выбрать; смета есть среди типов.
_SECTION_KEYS = [key for key in SECTIONS if key != ESTIMATE_KEY]

# Три способа добавить файлы: подпись, ключ, настройки поля загрузки.
_UPLOADS: tuple[tuple[str, str, str, dict[str, Any]], ...] = (
    ("Добавить папку", "folder", "Папка со всеми вложенными", {"accept_multiple_files": "directory"}),
    ("Добавить файлы", "files", "Один или несколько файлов", {"accept_multiple_files": True}),
    (
        "Добавить архив",
        "archive",
        "Архив zip, rar или 7z",
        {"accept_multiple_files": True, "type": ["zip", "rar", "7z"]},
    ),
)
_BOOK_TYPES = ["xlsx", "xlsm"]

# Ширина столбцов: файл, открыть, что это, учитывать, замечание, убрать.
_WIDTHS = [3, 1.2, 3.1, 1.2, 2.2, 1.1]
# То же в блоке «Проверьте файлы»: файл, открыть, что это, прочитать, проверен.
_DOUBT_WIDTHS = [3.4, 1.2, 3, 1.7, 1.3]


def _bump() -> None:
    st.session_state[_VERSION_KEY] = st.session_state.get(_VERSION_KEY, 0) + 1


def _save_choices(slug: str, changed: dict[str, DocOverride]) -> None:
    """Записать правки файлов и применить их к описи."""
    work = work_dir(slug)
    remember_used(slug)
    inv = load_inventory(work / _INVENTORY_NAME)
    hashes = source_hashes(inv.documents)
    for path, choice in changed.items():
        choice.source_sha256 = hashes[path]
    save_overrides(work / OVERRIDES_NAME, load_overrides(work / OVERRIDES_NAME) | changed)
    inv.warnings = [
        w for w in inv.warnings
        if not (w.startswith("правка описи не применена") and w.partition(": ")[2] in changed)
    ]
    save_inventory(apply_overrides(inv, changed), work / _INVENTORY_NAME)


def _current_choices(slug: str, inv: Inventory) -> dict[str, DocOverride]:
    """Не наследовать тип заменённого файла при новой отметке «Учитывать»."""
    hashes = source_hashes(inv.documents)
    choices = load_overrides(work_dir(slug) / OVERRIDES_NAME)
    return {
        path: choice for path, choice in choices.items()
        if choice.source_sha256 is None or choice.source_sha256 == hashes.get(path)
    }


def _override(slug: str, path: str, change: Callable[[DocOverride | None], DocOverride]) -> None:
    """Записать правку одного файла и применить её к описи."""
    old = _current_choices(slug, load_inventory(work_dir(slug) / _INVENTORY_NAME)).get(path)
    _save_choices(slug, {path: change(old)})


def set_type(slug: str, path: str, doc_type: DocType) -> None:
    """Задать тип файла; учитывать ли его, решается заново по типу."""
    _override(slug, path, lambda old: DocOverride(doc_type=doc_type))


def set_section(slug: str, path: str, section: str) -> None:
    """Задать раздел проектной документации.

    Раздел, где бывает оборудование или работы, читается целиком, прочие не читаются.
    """
    read = SECTIONS[section].search is not Search.NONE
    doc_type = whole_type(path) if read else DocType.PROJECT_SECTION
    _override(slug, path, lambda old: DocOverride(doc_type=doc_type, section=section))


def read_whole(slug: str, path: str, section: str | None) -> None:
    """Прочитать файл целиком, что бы ни решила программа; раздел остаётся."""
    _override(slug, path, lambda old: DocOverride(doc_type=whole_type(path), section=section))


def mark_checked(slug: str, path: str) -> None:
    """Запомнить, что человек посмотрел файл и оставил его как есть."""
    _override(slug, path, lambda old: (old or DocOverride()).model_copy(update={"checked": True}))


def set_relevant(slug: str, path: str, relevant: bool) -> None:
    """Учитывать файл или нет; заданный раньше тип остаётся."""
    _override(
        slug, path, lambda old: (old or DocOverride()).model_copy(update={"relevant": relevant})
    )


def _can_include(item: FileCheck) -> bool:
    """Файл сейчас не читается, но прочитать его можно; книга сметчика и копии не в счёт."""
    return (
        item.usable
        and not item.will_read
        and not item.copy
        and item.doc_type is not DocType.ANSWER_BOOK
        and is_supported(whole_type(item.path), PurePosixPath(item.path).suffix.lower())
    )


def include_all(slug: str) -> None:
    """Учитывать все файлы, которые программа умеет читать.

    Тип файла остаётся, если такой файл читается; иначе он читается целиком.
    """
    work = work_dir(slug)
    inv = load_inventory(work / _INVENTORY_NAME)
    overrides = _current_choices(slug, inv)
    changed = {}
    for item in check_composition(inv).files:
        if not _can_include(item):
            continue
        ext = PurePosixPath(item.path).suffix.lower()
        if item.doc_type is DocType.PROJECT_SECTION or not is_supported(item.doc_type, ext):
            changed[item.path] = DocOverride(
                doc_type=whole_type(item.path), section=item.section or None
            )
        else:
            old = overrides.get(item.path) or DocOverride()
            changed[item.path] = old.model_copy(update={"relevant": True})
    _save_choices(slug, changed)


def forget_choices(slug: str) -> None:
    """Забыть всё, что человек выбрал для файлов; решения программы вернёт проверка состава."""
    save_overrides(work_dir(slug) / OVERRIDES_NAME, {})


def _change(
    slug: str, action: Callable[[], None], shown: FileCheck | list[FileCheck] | None = None
) -> None:
    """Изменить опись, если обработка не идёт; ошибку показать на экране."""
    try:
        with storage_lock():
            require_tender(slug)
            status = latest_status(slug)
            if status is not None and status.active:
                raise ValueError("Дождитесь окончания обработки или остановите её")
            if shown is not None:
                current = load_inventory(work_dir(slug) / _INVENTORY_NAME)
                if isinstance(shown, FileCheck):
                    actual = source_hashes(current.documents).get(shown.path)
                    matches = bool(actual) and actual == shown.source_sha256
                else:
                    matches = check_composition(current).files == shown
                if not matches:
                    raise ValueError("Документы изменились. Обновите страницу и повторите выбор.")
            action()
    except (ValueError, OSError) as error:
        set_error(error)
    _bump()


def _on_type(slug: str, item: FileCheck, key: str) -> None:
    chosen = st.session_state[key]
    if chosen in SECTIONS:
        _change(slug, lambda: set_section(slug, item.path, chosen), item)
    else:
        _change(slug, lambda: set_type(slug, item.path, DocType(chosen)), item)


def _on_whole(slug: str, item: FileCheck) -> None:
    _change(slug, lambda: read_whole(slug, item.path, item.section or None), item)


def _on_checked(slug: str, item: FileCheck) -> None:
    _change(slug, lambda: mark_checked(slug, item.path), item)


def _on_relevant(slug: str, item: FileCheck, key: str) -> None:
    _change(slug, lambda: set_relevant(slug, item.path, st.session_state[key]), item)


def _files_change(
    slug: str, action: Callable[[], object], shown: FileCheck | list[FileCheck] | None = None
) -> None:
    """Изменить набор файлов и заново проверить состав."""

    def run() -> None:
        remember_used(slug)
        action()
        submit(slug, ["ingest"])

    _change(slug, run, shown)


def _on_check(slug: str) -> None:
    def check() -> None:
        # Нельзя читать незавершённую опись даже для запоминания состава.
        if not (work_dir(slug) / INGEST_PENDING).exists():
            remember_used(slug)
        submit(slug, ["ingest"])

    _change(slug, check)


def _on_remove(slug: str, item: FileCheck) -> None:
    _files_change(slug, lambda: remove_document(slug, item.path), item)


def _on_restore(slug: str, path: str) -> None:
    _files_change(slug, lambda: restore_document(slug, path))


def _on_add(slug: str, key: str) -> None:
    files = [(file.name, file) for file in st.session_state.get(key) or []]
    _files_change(slug, lambda: add_documents(slug, files))


def _on_book(slug: str, key: str, revision: tuple) -> None:
    def replace() -> None:
        book = st.session_state.get(key)
        if book is None:
            raise ValueError("Выберите книгу")
        try:
            replace_book(slug, book.name, book, expected=revision)
        except Exception as error:
            if type(error) is ValueError:
                raise
            raise ValueError("Не удалось заменить книгу. Проверьте файлы и свободное место.") from error
        st.session_state.pop("quality", None)

    _change(slug, replace)


def _on_title(slug: str, key: str) -> None:
    try:
        rename_tender(slug, st.session_state[key])
    except (ValueError, OSError) as error:
        set_error(error)
        _bump()


def _create() -> None:
    """Создать тендер и поставить проверку состава."""
    files = [
        (file.name, file)
        for _, name, _, _ in _UPLOADS
        for file in st.session_state.get(f"new-{name}") or []
    ]
    book = st.session_state.get("new-book")
    try:
        slug = create_tender(
            st.session_state.get("new-title") or "",
            files,
            (book.name, book) if book is not None else None,
        )
        submit(slug, ["ingest"])
    except (ValueError, OSError) as error:
        set_error(error)
        return
    go(DOCUMENTS, slug)


def _draft() -> None:
    """Новый тендер: название, файлы и необязательная книга."""
    title = page_title("Новый тендер", "draft")
    if folder_draft():
        return
    with title:
        st.button("Проверить состав", key="new-submit", type="primary", on_click=_create)
    st.text_input("Название тендера", key="new-title")
    for column, (label, name, hint, options) in zip(st.columns(len(_UPLOADS)), _UPLOADS):
        with column.container(border=True, key=f"table-new-{name}"):
            st.markdown(f"**{label}**")
            files = st.file_uploader(hint, key=f"new-{name}", **options)
            if files:
                st.caption(f"Выбрано файлов: {len(files)}")
    with st.container(border=True, key="table-new-book"):
        st.file_uploader(
            "Книга «Расчет» нужна только для проверки качества, можно не добавлять",
            type=_BOOK_TYPES,
            key="new-book",
        )
    muted("Сначала программа покажет, что будет прочитано и чего не хватает. Обработка начнётся по кнопке.")


def _add_buttons(slug: str, no: int, active: bool) -> None:
    """Название тендера и три кнопки добавления файлов."""
    title = next((info.title for info in list_tenders() if info.slug == slug), slug)
    with st.container(horizontal=True, vertical_alignment="bottom"):
        title_key = f"title-{slug}-{no}"
        st.text_input(
            "Название тендера", value=title, key=title_key, on_change=_on_title, args=(slug, title_key)
        )
        for label, name, hint, options in _UPLOADS:
            with st.popover(label, disabled=active, width="content"):
                key = f"add-{name}-{slug}-{no}"
                files = st.file_uploader(hint, key=key, **options)
                st.button(
                    "Добавить в тендер",
                    key=f"add-{name}",
                    type="primary",
                    disabled=not files,
                    on_click=_on_add,
                    args=(slug, key),
                )


def _kind_label(kind: str) -> str:
    """Название типа или раздела без сокращений."""
    return section_label(kind) or TYPE_LABELS[DocType(kind)]


def _kind_option(kind: str) -> str:
    """Название в списке: поиск Streamlit отличает «ё» от «е», а печатают обычно «е»."""
    return _kind_label(kind).replace("ё", "е")


def _kind_box(slug: str, item: FileCheck, key: str, active: bool) -> None:
    """Список «Что это»: сначала виды документов, затем разделы проектной документации."""
    current = item.section if item.section in _SECTION_KEYS else item.doc_type.value
    hidden = {DocType.ARCHIVE.value, DocType.PROJECT_SECTION.value} - {current}
    options = [kind.value for kind in TYPE_LABELS if kind.value not in hidden] + _SECTION_KEYS
    st.selectbox(
        "Что это",
        options,
        index=options.index(current),
        format_func=_kind_option,
        key=key,
        icon=":material/search:",
        filter_mode="contains",
        label_visibility="collapsed",
        disabled=active or not item.usable,
        on_change=_on_type,
        args=(slug, item, key),
    )


def _file_name(item: FileCheck, note: str = "") -> str:
    """Имя файла, его папка и, если нужно, замечание."""
    folder, _, name = item.title.rpartition("/")
    return (
        f'<div class="ta-file">{html.escape(name)}</div>'
        f'<div class="ta-muted ta-file">{html.escape(folder)}</div>'
        + (f'<div class="ta-note">{html.escape(note)}</div>' if note else "")
    )


def _doubtful(slug: str, no: int, items: list[FileCheck], active: bool) -> None:
    """Файлы, из которых оборудование не взято: человек проверяет, не ошиблась ли программа."""
    if not items:
        return
    note_box(
        f"Проверьте файлы: {len(items)}",
        "Оборудование и материалы из них не взяты. Откройте файл: если он нужен, выберите, что это, "
        "или нажмите «Прочитать целиком». Если не нужен, нажмите «Проверен».",
    )
    with st.container(border=True, key="table-doubtful"):
        for number, item in enumerate(items):
            with st.container(key=f"row-doubtful-{number}"):
                columns = st.columns(_DOUBT_WIDTHS, vertical_alignment="center")
                columns[0].html(_file_name(item, item.doubt))
                ident = widget_id(item)
                with columns[1]:
                    file_button(slug, item.path, f"doubt-{slug}-{no}-{ident}")
                with columns[2]:
                    _kind_box(slug, item, f"doubt-type-{slug}-{no}-{ident}", active)
                columns[3].button(
                    "Прочитать целиком",
                    key=f"doubt-read-{number}",
                    disabled=active,
                    on_click=_on_whole,
                    args=(slug, item),
                )
                columns[4].button(
                    "Проверен",
                    key=f"doubt-checked-{number}",
                    type="tertiary",
                    disabled=active,
                    on_click=_on_checked,
                    args=(slug, item),
                )


def widget_id(item: FileCheck) -> str:
    """Часть ключа полей файла: зависит от файла и его значений в описи.

    По номеру строки ключ давать нельзя: когда файл убран, поля следующих
    строк показали бы значения соседей.
    """
    text = f"{item.path}|{item.source_sha256}|{item.doc_type.value}|{item.section}|{item.relevant}"
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def _file_row(slug: str, no: int, number: int, item: FileCheck, active: bool) -> None:
    """Строка файла: открыть, что это, учитывать ли, замечание, «Убрать»."""
    with st.container(key=f"row-file-{number}"):
        columns = st.columns(_WIDTHS, vertical_alignment="center")
        columns[0].html(_file_name(item))
        ident = widget_id(item)
        with columns[1]:
            file_button(slug, item.path, f"{slug}-{no}-{ident}")
        with columns[2]:
            _kind_box(slug, item, f"doc-type-{slug}-{no}-{ident}", active)
        relevant_key = f"doc-relevant-{slug}-{no}-{ident}"
        columns[3].checkbox(
            "Да" if item.relevant else "Нет",
            value=item.relevant,
            key=relevant_key,
            disabled=active or not item.usable,
            on_change=_on_relevant,
            args=(slug, item, relevant_key),
        )
        columns[4].html(
            f'<div class="ta-muted">{html.escape(item.search)}</div>'
            f'<div class="ta-note">{html.escape(item.note)}</div>'
        )
        columns[5].button(
            "Убрать",
            key=f"danger-remove-{number}",
            type="tertiary",
            disabled=active,
            on_click=_on_remove,
            args=(slug, item),
        )


def _find(items: list[FileCheck], text: str) -> list[FileCheck]:
    """Файлы, подходящие под запрос: по имени, папке, виду документа и замечанию."""
    return [
        item
        for item in items
        if matches(text, item.title, _kind_label(item.section or item.doc_type.value), item.note)
    ]


def _place_box(slug: str, place: Place, title: str | None) -> None:
    """Откуда пришли: строка, её место в файле и дорога обратно.

    Args:
        slug: Имя тендера.
        place: Место строки.
        title: Путь файла для показа; ``None``, если файла в тендере нет.
    """
    with st.container(border=True, key="table-place"):
        st.html(
            f'<div class="ta-name">{html.escape(place.title)}</div>'
            f'<div class="ta-muted ta-file">{html.escape(source_place(place.source))}</div>'
        )
        if title is None:
            st.warning("Этого файла в тендере уже нет.")
        with st.container(horizontal=True):
            if title is not None and st.button("Показать место", key="place-show", type="primary"):
                view_place(slug, place)
            if place.screen:
                st.button(f"Назад: {place.screen}", key="place-back", on_click=go_back)
            st.button("Все файлы", key="place-close", type="tertiary", on_click=_all_files, args=(slug,))


def _all_files(slug: str) -> None:
    """Забыть место и снова показать все файлы."""
    close_place()
    st.session_state[files_search_key(slug)] = ""


@st.dialog("Добавить все файлы?")
def _include_dialog(slug: str, count: int, skipped: int, items: list[FileCheck]) -> None:
    st.write(
        f"Программа прочитает целиком и те файлы, которые сейчас не учитываются: {count}. "
        "В перечне может появиться много лишних строк."
    )
    if skipped:
        st.write(f"Не добавятся копии, архивы, книга расчёта и файлы, которые программа не читает: {skipped}.")
    with st.container(horizontal=True):
        if st.button("Добавить все", key="files-yes", type="primary"):
            _change(slug, lambda: include_all(slug), items)
            st.rerun()
        if st.button("Не менять", key="files-no"):
            st.rerun()


@st.dialog("Вернуть в исходное состояние?")
def _forget_dialog(slug: str, count: int, items: list[FileCheck]) -> None:
    st.write(
        f"Файлов, для которых вы что-то выбрали: {count}. Для них снова будет то, что программа "
        "определила сама: что это за файл и учитывать ли его. Отметки «Проверен» тоже снимутся."
    )
    st.write("Ваш выбор сотрётся, вернуть его кнопкой будет нельзя. Сами файлы останутся на месте.")
    with st.container(horizontal=True):
        if st.button("Вернуть в исходное состояние", key="files-yes", type="primary"):
            _files_change(slug, lambda: forget_choices(slug), items)
            st.rerun()
        if st.button("Не менять", key="files-no"):
            st.rerun()


def _all_buttons(slug: str, items: list[FileCheck], active: bool) -> None:
    """Действия сразу со всеми файлами: учитывать все и вернуть решения программы."""
    count = sum(map(_can_include, items))
    skipped = sum(not item.will_read for item in items) - count
    try:
        chosen = len(load_overrides(work_dir(slug) / OVERRIDES_NAME))
    except (ValueError, OSError) as error:
        st.warning(f"Выбор файлов не читается: {error}")
        chosen = 0
    with st.container(horizontal=True, key="files-all"):
        if st.button("Добавить все", key="files-include", icon=":material/done_all:", disabled=active or not count):
            _include_dialog(slug, count, skipped, items)
        if st.button("Вернуть в исходное состояние", key="files-forget", icon=":material/undo:", disabled=active or not chosen):
            _forget_dialog(slug, chosen, items)


def _files_table(
    slug: str, no: int, found: Composition, shown: list[FileCheck], active: bool
) -> None:
    """Файлы пакета и итог: сколько всего и сколько будет прочитано."""
    will_read = sum(item.will_read for item in found.files)
    muted(
        f"Файлов: {len(found.files)}. Будет прочитано: {will_read}. "
        f"Не читается: {len(found.unread)}."
        + (f" Показано: {len(shown)}." if len(shown) < len(found.files) else "")
    )
    _all_buttons(slug, found.files, active)
    if found.files and not shown:
        st.info("Таких файлов нет.")
        return
    muted("Чтобы не листать список «Что это», нажмите на него и начните печатать, например «смета».")
    with st.container(border=True, key="table-files"):
        for column, title in zip(st.columns(_WIDTHS), ("Файл", "", "Что это", "Учитывать", "Замечание")):
            column.html(f'<div class="ta-muted">{title}</div>')
        for number, item in enumerate(shown):
            _file_row(slug, no, number, item, active)


def _removed(slug: str, active: bool) -> None:
    """Убранные файлы с кнопкой возврата."""
    paths = removed_files(slug)
    if not paths:
        return
    with st.expander(f"Убранные файлы: {len(paths)}"):
        for number, path in enumerate(paths):
            left, right = st.columns([5, 1], vertical_alignment="center")
            left.text(path)
            right.button(
                "Вернуть",
                key=f"file-restore-{number}",
                disabled=active,
                on_click=_on_restore,
                args=(slug, path),
            )


def _book(slug: str, no: int, active: bool, shown: BookState) -> None:
    """Книга «Расчет»: есть ли она, добавить или заменить."""
    has_book = (gold_dir() / f"{slug}.json").is_file()
    with st.container(
        border=True,
        key="table-book",
        horizontal=True,
        horizontal_alignment="distribute",
        vertical_alignment="center",
    ):
        state = "Сейчас добавлена." if has_book else "Сейчас не добавлена."
        st.markdown(f"Книга «Расчет» нужна только для проверки качества. {state}", width="content")
        with st.popover(
            "Заменить книгу" if has_book else "Добавить книгу", disabled=active, width="content"
        ):
            key = f"book-{slug}-{no}"
            book = st.file_uploader("Книга Excel", type=_BOOK_TYPES, key=key)
            if book and has_book and shown.report:
                name = calculations.current_label(shown) if local_mode() else "текущий эталон"
                st.text(f"Заменить {name} на новый загружаемый файл «{book.name}»? "
                        "Прежняя версия сохранится.")
            st.button(
                "Сохранить книгу",
                key="book-save",
                type="primary",
                disabled=book is None,
                on_click=_on_book,
                args=(slug, key, shown.revision),
            )


def _files(slug: str, no: int, found: Composition, active: bool) -> None:
    """Место, к которому перешли с другого экрана, поиск и файлы."""
    search_key = files_search_key(slug)
    place = current_place(slug)
    if place is not None:
        titles = {item.path: item.title for item in found.files}
        title = titles.get(place.source.file)
        if take_new():
            # Остаётся один нужный файл, чтобы его не искать в длинном списке.
            st.session_state[search_key] = title or ""
            if title is not None:
                view_place(slug, place)
        _place_box(slug, place, title)
    text = search_box("Поиск файла по имени, папке или виду документа", search_key)
    shown = _find(found.files, text)
    # Поиск не прячет файлы, которые надо проверить: найденное встаёт над ними.
    if text.strip():
        _files_table(slug, no, found, shown, active)
        _doubtful(slug, no, found.doubtful, active)
    else:
        _doubtful(slug, no, found.doubtful, active)
        _files_table(slug, no, found, shown, active)


@st.fragment(run_every=2)
def _wait(slug: str, seen: tuple[str, str]) -> None:
    """Пока задача идёт, следить за ней и обновить экран, когда она закончится."""
    status = latest_status(slug)
    if status is None or (status.id, status.state) != seen:
        st.rerun()
    worker_warning()
    if status.check_only:
        st.info("Проверяю состав документов…")
    else:
        st.info("Идёт обработка. Менять документы можно после её окончания.")


def _load(slug: str) -> Inventory | None:
    """Опись тендера; нет описи — ``None``, испорченная показывается как ошибка."""
    path = work_dir(slug) / _INVENTORY_NAME
    if not path.is_file():
        return None
    try:
        return load_inventory(path)
    except (ValueError, OSError) as error:
        st.error(f"Опись не читается, проверьте состав ещё раз: {error}")
        return None


def _check_failed(status: JobStatus | None) -> bool:
    """Последней была проверка состава, и она не закончилась."""
    return status is not None and status.check_only and status.state in ("error", "stopped")


def render(slug: str | None) -> None:
    """Документы выбранного тендера либо форма нового."""
    if slug is None or is_draft():
        _draft()
        return

    status = latest_status(slug)
    active = status is not None and status.active
    failed = _check_failed(status)
    no = st.session_state.setdefault(_VERSION_KEY, 0)
    title = page_title("Документы", "documents")
    inv = _load(slug)
    outdated = is_outdated(slug)
    with title:
        if inv is None or failed:
            st.button(
                "Проверить состав",
                key="check-start",
                type="primary",
                disabled=active,
                on_click=_on_check,
                args=(slug,),
            )
        else:
            start_button(slug, active=active, changed=outdated, disabled=not raw_files(slug))

    _add_buttons(slug, no, active)
    if st.session_state.pop("imported", None) == slug:
        st.success("Документы импортированы. Чтобы начать работу, нажмите «Проверить состав».")
    shown = calculations.load_state(slug)
    if shown:
        calculations.render(shown, active)
    if active:
        _wait(slug, (status.id, status.state))
    elif failed:
        st.error(status.error or "Проверка состава остановлена")
    if outdated and not active:
        note_box(
            "Документы или их типы изменены, перечень устарел",
            "Нажмите «Применить и обработать заново», чтобы собрать перечень с изменениями.",
        )

    if inv is None:
        if not active:
            st.info("Состав ещё не проверен.")
    else:
        if not active:
            warning = inventory_warning(inv, data_dir() / "tenders" / slug / "raw", work_dir(slug))
            if warning:
                action = "" if warning == UNVERIFIED else " Чтобы обновить опись и перечень, запустите обработку."
                note_box(warning, action.strip())
        for warning in inv.warnings:
            if warning.startswith("правка описи не применена"):
                note_box("Проверьте ручной выбор документов", warning)
        found = check_composition(inv)
        if not found.has_tech_part:
            note_box("Не найдена техническая часть", "Перечень может получиться неполным.")
        _files(slug, no, found, active)
    _removed(slug, active)
    if shown:
        _book(slug, no, active, shown)
