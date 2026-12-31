"""Путь выбирается только в диалоге рабочего стола локального сервера."""

import subprocess
import sys
from pathlib import Path

import streamlit as st

from tender.folder_import import FolderPreview, import_tender_folder, preview_folder
from tender.ui.state import DOCUMENTS, TENDERS, go, set_error
from tender.ui.style import muted

_FOLDER = "Импортировать папку тендера"
_MANUAL = "Добавить документы вручную"


def local_mode() -> bool:
    # Не доверяем Host, адресу из заголовков прокси или параметрам страницы.
    return "--local-folder" in sys.argv and st.get_option("server.address") == "127.0.0.1"


def pick_folder() -> Path | None:
    if not local_mode():
        raise ValueError("Выбор папки доступен только в локальном режиме.")
    try:
        result = subprocess.run(
            ["/usr/bin/zenity", "--file-selection", "--directory",
             "--title=Выберите папку одного тендера"],
            capture_output=True, timeout=600,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ValueError("Не удалось открыть окно выбора папки. Проверьте запуск Zenity.") from error
    if result.returncode == 1 and (not result.stderr or result.stdout == b"\n"):
        return None
    if result.returncode:
        raise ValueError("Выбор отменён или окно выбора папки недоступно.")
    path = Path(result.stdout.decode().removesuffix("\n"))
    if not path.is_absolute():
        raise ValueError("Выберите локальную папку.")
    return path


def _pick() -> None:
    try:
        with st.spinner("Выберите папку в окне рабочего стола…"):
            path = pick_folder()
        if path is None:
            return
        _clear()
        with st.spinner("Проверяю документы и сравниваю расчётные книги…"):
            st.session_state["folder-preview"] = preview_folder(path)
        st.session_state["folder-title"] = path.name
    except ValueError as error:
        set_error(str(error) if type(error) is ValueError else "Не удалось проверить папку.")
    except Exception:
        set_error("Не удалось проверить папку. Проверьте доступ к файлам и свободное место.")


def _clear() -> None:
    st.session_state.pop("folder-preview", None)


def _confirm(preview: FolderPreview) -> None:
    if not local_mode() or st.session_state.get("folder-preview") is not preview:
        set_error("Повторите выбор папки.")
        return
    try:
        with st.spinner("Копирую файлы и повторно проверяю состав…"):
            result = import_tender_folder(
                preview.source, st.session_state["folder-title"], preview=preview,
            )
    except ValueError as error:
        if type(error) is ValueError and ("уже занято" in str(error) or "Введите название" in str(error)):
            set_error(error)
            return
        _clear()
        set_error("Не удалось подтвердить состав папки. Проверьте файлы и выберите папку заново. "
                  + (str(error) if type(error) is ValueError else ""))
        return
    except Exception:
        _clear()
        set_error("Не удалось завершить импорт. Проверьте список тендеров и повторите проверку.")
        return
    st.session_state["imported"] = result.slug
    go(DOCUMENTS, result.slug)


def folder_draft() -> bool:
    """Вернуть False для прежней формы ручного добавления."""
    if not local_mode():
        return False
    mode = st.segmented_control(
        "Способ создания", [_FOLDER, _MANUAL], default=_FOLDER, key="new-mode",
        on_change=_clear, label_visibility="collapsed",
    )
    if mode == _MANUAL:
        return False
    preview = st.session_state.get("folder-preview")
    if preview is None:
        st.write("Выберите папку, внутри которой лежат «Документы с площадки» и, "
                 "если есть, «Расчёты».")
        muted("Сначала покажем состав. Посторонние папки и файлы не читаются.")
    else:
        from tender.ui.calculations import preview_summary

        st.text_input("Название тендера", key="folder-title")
        preview_summary(preview.report)
    with st.container(horizontal=True):
        if preview:
            st.button("Импортировать тендер", key="folder-import", type="primary",
                      on_click=_confirm, args=(preview,))
        st.button("Выбрать другую папку" if preview else "Выбрать папку", key="folder-pick",
                  type="secondary" if preview else "primary", on_click=_pick)
        st.button("Отмена", key="folder-cancel", on_click=go, args=(TENDERS,))
    return True
