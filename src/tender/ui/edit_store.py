"""Запись правок с экрана: сохранение, журнал для разработчика и «Отменить»."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import streamlit as st

from tender.config import work_dir
from tender.edited_export import STALE_TEXT, write_feedback
from tender.edits import Edits, open_edits, save_edits
from tender.schema import Position
from tender.storage_lock import storage_lock
from tender.ui.selection import set_current
from tender.ui.state import set_error

__all__ = ["bump", "can_undo", "change_edits", "save_change", "select_after", "undo", "update_journal"]

# Сколько последних действий можно отменить.
_UNDO_LIMIT = 20


@dataclass(frozen=True, slots=True)
class _Step:
    """Действие, которое можно отменить: правки до него и после."""

    label: str
    before: str
    after: str


def bump() -> None:
    """Сменить номер таблицы: новый ключ виджета сбрасывает выбор строки."""
    st.session_state["table-no"] = st.session_state.get("table-no", 0) + 1


def select_after(slug: str, row: tuple[int | None, int | None]) -> None:
    """Сделать строку открытой: номер в собранном перечне и номер добавленной."""
    set_current(f"positions-{slug}", row)


def _steps(slug: str) -> list[_Step]:
    return st.session_state.setdefault(f"undo-{slug}", [])


def update_journal(slug: str) -> None:
    """Обновить журнал правок. Его сбой не мешает работе: сами правки уже записаны."""
    try:
        write_feedback(slug)
    except (ValueError, OSError):
        pass


@storage_lock()
def save_change(
    slug: str, label: str, change: Callable[[list[Position], Edits], Edits]
) -> None:
    """Изменить правки тендера и запомнить действие для отмены.

    Args:
        slug: Имя тендера.
        label: Что сделано, для подсказки у кнопки «Отменить».
        change: Возвращает новые правки по собранному перечню и прежним правкам.

    Raises:
        ValueError: Правки относятся к прежней сборке или изменение невозможно.
        OSError: Файл правок не записан.
    """
    work = work_dir(slug)
    positions, edits, stale = open_edits(work)
    if stale:
        raise ValueError(STALE_TEXT)
    before = edits.model_dump_json()
    changed = change(positions, edits)
    save_edits(work / "edits.json", changed)
    steps = _steps(slug)
    steps.append(_Step(label, before, changed.model_dump_json()))
    del steps[:-_UNDO_LIMIT]
    update_journal(slug)
    bump()


def change_edits(
    slug: str, label: str, change: Callable[[list[Position], Edits], Edits]
) -> bool:
    """То же для кнопок: ошибка показывается на экране. ``True``, если записано."""
    try:
        save_change(slug, label, change)
    except (ValueError, OSError) as error:
        set_error(error)
        return False
    return True


def can_undo(slug: str, edits: Edits) -> str | None:
    """Название действия, которое отменит кнопка; ``None``, если отменять нечего.

    Если правки с тех пор изменились не здесь (другая вкладка, новая сборка),
    отмена стёрла бы чужое изменение, поэтому её нет.
    """
    steps = _steps(slug)
    if not steps or steps[-1].after != edits.model_dump_json():
        return None
    return steps[-1].label


@storage_lock()
def undo(slug: str) -> None:
    """Отменить последнее действие с правками."""
    work = work_dir(slug)
    try:
        _, edits, _ = open_edits(work)
        if can_undo(slug, edits) is None:
            raise ValueError("Перечень изменился, отменить уже нельзя")
        restored = Edits.model_validate_json(_steps(slug)[-1].before)
        restored._revision = edits._revision
        save_edits(work / "edits.json", restored)
    except (ValueError, OSError) as error:
        set_error(error)
        return
    _steps(slug).pop()
    update_journal(slug)
    bump()
