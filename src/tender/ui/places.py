"""Переход от строки к её файлу на экране «Документы» и обратно."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

import streamlit as st

from tender.schema import Position, SourceRef
from tender.ui.state import DOCUMENTS, PLACE_KEY, current_screen, go

__all__ = [
    "OPEN_LABEL",
    "Place",
    "close_place",
    "current_place",
    "first_place",
    "go_back",
    "open_clicked",
    "open_column",
    "open_labels",
    "open_place",
    "take_new",
]

# Надпись на кнопке в строке таблицы.
OPEN_LABEL = "Открыть"

# В таблице кнопка выглядит как текст, поэтому рядом стоит значок.
_TABLE_LABEL = f":material/open_in_new: {OPEN_LABEL}"

_NEW_KEY = "place-new"


@dataclass(frozen=True, slots=True)
class Place:
    """Место строки в документе.

    Attributes:
        source: Файл, лист, страница, таблица и строка.
        title: Название строки, чтобы её было легко найти глазами.
        screen: Экран, с которого пришли.
        slug: Тендер.
    """

    source: SourceRef
    title: str
    screen: str = ""
    slug: str = ""


def first_place(position: Position, title: str) -> Place | None:
    """Первое место позиции; ``None``, если строку добавили вручную."""
    return Place(position.sources[0], title) if position.sources else None


def open_place(slug: str, place: Place) -> None:
    """Показать место на экране «Документы». Вызывать только из ``on_click``."""
    screen = current_screen()
    go(DOCUMENTS)
    st.session_state[PLACE_KEY] = Place(place.source, place.title, screen, slug)
    st.session_state[_NEW_KEY] = True


def current_place(slug: str) -> Place | None:
    """Место, к которому перешли, если оно в этом тендере."""
    place = st.session_state.get(PLACE_KEY)
    return place if place is not None and place.slug == slug else None


def take_new() -> bool:
    """True один раз после перехода: пора открыть просмотр."""
    return st.session_state.pop(_NEW_KEY, False)


def close_place() -> None:
    """Забыть место."""
    st.session_state.pop(PLACE_KEY, None)
    st.session_state.pop(_NEW_KEY, None)


def go_back() -> None:
    """Вернуться на экран, с которого пришли."""
    place = st.session_state.get(PLACE_KEY)
    if place is not None and place.screen:
        go(place.screen)


def open_clicked(
    slug: str,
    key: str,
    places: Sequence[Place | None],
    remember: Callable[[int], None] | None = None,
) -> None:
    """Обработать нажатие кнопки в строке таблицы ``places``."""
    click = st.session_state.get(key)
    if click is None or click["row"] >= len(places) or places[click["row"]] is None:
        return
    if remember is not None:
        remember(click["row"])
    open_place(slug, places[click["row"]])


def open_labels(places: Sequence[Place | None]) -> list[str]:
    """Надписи кнопок: у строки без файла кнопки нет."""
    return [_TABLE_LABEL if place is not None else "" for place in places]


def open_column(
    slug: str,
    key: str,
    places: Sequence[Place | None],
    remember: Callable[[int], None] | None = None,
) -> object:
    """Столбец с кнопкой «Открыть» для таблицы, строкам которой отвечают ``places``.

    Args:
        slug: Имя тендера.
        key: Ключ нажатия, свой у каждой таблицы.
        places: Места строк таблицы по порядку.
        remember: Вызывается с номером строки перед переходом, чтобы вернуться к ней.
    """
    return st.column_config.ButtonColumn(
        "Документ",
        width=105,
        type="tertiary",
        key=key,
        on_click=open_clicked,
        args=(slug, key, places, remember),
    )
