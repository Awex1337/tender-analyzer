"""Экран «Тендеры»: список, переименование, удаление в корзину и возврат."""

from __future__ import annotations

import html

import streamlit as st

from tender.tender_files import raw_files
from tender.trash import TrashItem, delete_tender, edit_count, empty_trash, list_trash, restore_tender
from tender.ui.rows import matches
from tender.ui.search import search_box
from tender.ui.state import DOCUMENTS, POSITIONS, PROCESSING, go, open_draft, set_error
from tender.ui.style import count_text, muted, page_title
from tender.used_documents import is_outdated
from tender.workspace import TenderInfo, list_tenders, rename_tender

# Подписи состояний задачи на экране списка.
STATES: dict[str, str] = {
    "queued": "В очереди",
    "running": "Обрабатывается",
    "done": "Перечень готов",
    "error": "Ошибка",
    "stopped": "Остановлен",
}

NOT_PROCESSED = "Не обработан"
CHECKING = "Проверяется состав"
OUTDATED = "Перечень устарел"

# Ширина столбцов: название, дата, состояние, действия.
_WIDTHS = [3.1, 1.95, 1.9, 4.8]


def tender_state(info: TenderInfo) -> str:
    """Подпись состояния тендера.

    Проверка состава перечня не собирает, поэтому после неё состояние зависит
    от того, есть ли перечень.
    """
    status = info.status
    if status is not None and status.check_only and status.active:
        return CHECKING
    if status is not None and status.state != "done" and not status.check_only:
        return STATES[status.state]
    if not info.has_result:
        return NOT_PROCESSED
    return OUTDATED if is_outdated(info.slug) else STATES["done"]


def contents_text(files: int, edits: int) -> str:
    """Сколько в тендере файлов и ручных правок."""
    fixed = count_text(edits, "правка", "правки", "правок") if edits else "правок нет"
    return f"{count_text(files, 'файл', 'файла', 'файлов')}, {fixed}"


def _screen(info: TenderInfo) -> str:
    """Экран, который открывает кнопка «Открыть»."""
    if info.status is not None and info.status.active and not info.status.check_only:
        return PROCESSING
    return POSITIONS if info.has_result else DOCUMENTS


def _restore(name: str) -> None:
    try:
        st.session_state["slug"] = restore_tender(name)
    except (ValueError, OSError) as error:
        set_error(error)


@st.dialog("Переименовать тендер")
def _rename_dialog(info: TenderInfo) -> None:
    title = st.text_input("Название", value=info.title, key="rename-title")
    if st.button("Сохранить", type="primary", key="rename-save"):
        try:
            rename_tender(info.slug, title)
        except (ValueError, OSError) as error:
            st.error(str(error))
            return
        st.rerun()


@st.dialog("Удалить тендер?")
def _delete_dialog(info: TenderInfo) -> None:
    st.html(f'<div class="ta-name">{html.escape(info.title)}</div>')
    st.write(contents_text(len(raw_files(info.slug)), edit_count(info.slug)))
    if info.status is not None and info.status.active:
        st.write("Обработка будет остановлена.")
    st.write("Тендер попадёт в корзину, оттуда его можно вернуть вместе с документами и правками.")
    with st.container(horizontal=True):
        confirmed = st.button("Удалить", type="primary", key="delete-confirm")
        if st.button("Отмена", key="delete-cancel"):
            st.rerun()
    if confirmed:
        try:
            with st.spinner("Удаляю…"):
                delete_tender(info.slug)
        except (ValueError, OSError) as error:
            st.error(str(error))
            return
        st.rerun()


@st.dialog("Очистить корзину?")
def _empty_dialog(items: list[TrashItem]) -> None:
    """Показать, что будет стёрто, и стереть ровно это."""
    count = count_text(len(items), "тендер", "тендера", "тендеров")
    st.write(f"Будет стёрто навсегда: {count}, вместе с документами, перечнем, правками и книгой.")
    names = "".join(f"<li>{html.escape(item.title)}</li>" for item in items)
    st.html(f'<ul class="ta-file">{names}</ul>')
    st.write("**Вернуть их будет нельзя.** Тендеры из списка выше корзины не изменятся.")
    with st.container(horizontal=True):
        confirmed = st.button("Стереть навсегда", type="primary", key="empty-confirm")
        if st.button("Отмена", key="empty-cancel"):
            st.rerun()
    if confirmed:
        try:
            with st.spinner("Стираю…"):
                empty_trash([item.name for item in items])
        except (ValueError, OSError) as error:
            st.error(str(error))
            return
        st.rerun()


def _cell(column: st.delta_generator.DeltaGenerator, title: str, below: str = "") -> None:
    """Название и строка сведений под ним."""
    column.html(
        f'<div class="ta-name">{html.escape(title)}</div>'
        f'<div class="ta-muted">{html.escape(below)}</div>'
    )


def _table(infos: list[TenderInfo]) -> None:
    """Список тендеров с действиями."""
    with st.container(border=True, key="table-tenders"):
        for column, title in zip(st.columns(_WIDTHS), ("Название", "Создан", "Состояние", "Действия")):
            column.html(f'<div class="ta-muted">{title}</div>')
        for info in infos:
            with st.container(key=f"row-{info.slug}"):
                columns = st.columns(_WIDTHS, vertical_alignment="center")
                _cell(
                    columns[0],
                    info.title,
                    contents_text(len(raw_files(info.slug)), edit_count(info.slug)),
                )
                columns[1].html(f'<div class="ta-date">{info.created_at:%d.%m.%Y}</div>')
                columns[2].write(tender_state(info))
                # В узком окне кнопки переходят на новую строку, а не обрезаются.
                with columns[3].container(horizontal=True, vertical_alignment="center"):
                    st.button(
                        "Открыть",
                        key=f"open-{info.slug}",
                        on_click=go,
                        args=(_screen(info), info.slug),
                    )
                    if st.button("Переименовать", key=f"rename-{info.slug}", type="tertiary"):
                        _rename_dialog(info)
                    if st.button("Удалить", key=f"danger-delete-{info.slug}", type="tertiary"):
                        _delete_dialog(info)


def _trash() -> None:
    """Корзина: удалённые тендеры, возврат и очистка."""
    issues: list[str] = []
    items = list_trash(issues)
    with st.container(
        horizontal=True, horizontal_alignment="distribute", vertical_alignment="center"
    ):
        st.subheader("Корзина", width="content")
        if items and st.button("Очистить корзину", key="danger-empty-trash", type="tertiary"):
            _empty_dialog(items)
    for issue in issues:
        st.warning(issue)
    if not items and issues:
        return
    if not items:
        muted("Пусто. Удалённые тендеры появятся здесь, их можно вернуть вместе с документами и правками.")
        return
    with st.container(border=True, key="table-trash"):
        for number, item in enumerate(items):
            with st.container(key=f"row-trash-{number}"):
                columns = st.columns([5.1, 3.5, 3.2], vertical_alignment="center")
                _cell(columns[0], item.title, contents_text(item.files, item.edits))
                columns[1].write(f"Удалён {item.deleted_at:%d.%m.%Y %H:%M}")
                if item.erasing:
                    columns[2].warning("Очистка прервана. Повторите очистку корзины.")
                    continue
                columns[2].button(
                    "Вернуть", key=f"restore-{item.name}", on_click=_restore, args=(item.name,)
                )


def render(slug: str | None) -> None:
    """Список тендеров и корзина."""
    with page_title("Тендеры", "tenders"):
        st.button("Новый тендер", key="new-tender", type="primary", on_click=open_draft)

    infos = list_tenders()
    if infos:
        text = search_box("Поиск тендера по названию", "search-tenders")
        found = [info for info in infos if matches(text, info.title, info.slug)]
        if found:
            _table(found)
        else:
            st.info("Таких тендеров нет.")
    else:
        st.info("Тендеров пока нет.")
    _trash()
