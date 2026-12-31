"""Состояние Streamlit-приложения: экран, тендер, новый тендер и ошибки."""

from __future__ import annotations

import streamlit as st

# Экраны, на которые ведут кнопки других экранов.
TENDERS = "Тендеры"
DOCUMENTS = "Документы"
PROCESSING = "Обработка"
POSITIONS = "Перечень"
FULL = "Полный перечень"
QUALITY = "Качество"

# Место в документе, к которому перешли от строки (см. ``ui/places.py``).
PLACE_KEY = "place"

# Признак того, что на экране «Документы» собирают новый тендер.
_DRAFT_KEY = "draft"


def files_search_key(slug: str) -> str:
    """Ключ поля поиска на «Документах»."""
    return f"search-files-{slug}"


def go(screen: str, slug: str | None = None) -> None:
    """Переключить экран и, при необходимости, тендер.

    Вызывать только из ``on_click``: Streamlit запрещает менять значение
    виджета после того, как виджет создан.
    """
    st.session_state["screen"] = screen
    # Место строки показывают только сразу после перехода к нему. Вместе с ним уходит
    # поиск по его файлу, иначе «Документы» так и остались бы с одним файлом.
    place = st.session_state.pop(PLACE_KEY, None)
    if place is not None:
        st.session_state[files_search_key(place.slug)] = ""
    close_draft()
    if slug is not None:
        st.session_state["slug"] = slug


def _shown_now() -> tuple[str, str | None]:
    return current_screen(), st.session_state.get("slug")


def just_entered() -> bool:
    """True, пока экран не показан целиком после перехода с другого экрана или тендера."""
    return st.session_state.get("shown") != _shown_now()


def mark_shown() -> None:
    """Запомнить, что экран показан. Вызывать последней."""
    st.session_state["shown"] = _shown_now()


def current_screen() -> str:
    """Открытый экран."""
    return st.session_state.get("screen") or TENDERS


def open_draft() -> None:
    """Открыть экран «Документы» для нового тендера."""
    go(DOCUMENTS)
    st.session_state[_DRAFT_KEY] = True


def close_draft() -> None:
    """Вернуться от нового тендера к выбранному."""
    st.session_state.pop(_DRAFT_KEY, None)
    st.session_state.pop("folder-preview", None)


def is_draft() -> bool:
    """Собирают ли сейчас новый тендер."""
    return bool(st.session_state.get(_DRAFT_KEY))


def set_error(error: object) -> None:
    """Запомнить текст ошибки, чтобы показать его при следующем запуске."""
    st.session_state["error"] = str(error)


def show_error() -> None:
    """Показать сохранённую ошибку один раз и забыть её."""
    error = st.session_state.pop("error", None)
    if error is not None:
        st.error(error)
