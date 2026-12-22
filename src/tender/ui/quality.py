"""Экран «Качество»: сверка собранного перечня с эталоном по кнопке.

Сверка занимает секунды, поэтому она выполняется только по нажатию кнопки
``Рассчитать``: результат кладётся в ``st.session_state`` вместе с подписью
исходных данных, а показывается лишь пока подпись не изменилась.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import streamlit as st

from tender.bench import read_bench_rows
from tender.config import gold_dir, work_dir
from tender.edited_export import write_feedback
from tender.edits import final_positions, open_edits
from tender.evaluate import EvalReport, evaluate
from tender.review import name_with_mark, unit_or_dash
from tender.schema import Position, PositionList, load_positions
from tender.ui.rows import format_quantity
from tender.ui.state import set_error

__all__ = ["compare", "render"]

# Имя файла эталонного листа тендера в каталоге эталонов.
_GOLD_SUFFIX = ".json"

# Имя файла собранного перечня в рабочем каталоге тендера.
_RESULT_NAME = "result.json"

# Сколько последних строк журнала ``bench.csv`` показывает экран.
_HISTORY_ROWS = 10

# Прочерк вместо значения, которого нет.
_BLANK = "—"


def _percent(value: float) -> str:
    """Доля в виде процента: ``0.833`` -> ``83.3 %``."""
    return f"{value * 100:.1f} %"


def _delta(before: float, after: float) -> str:
    """Изменение доли в процентных пунктах со знаком."""
    return f"{(after - before) * 100:+.1f} п.п."


def _positions_table(positions: list[Position]) -> list[dict[str, str]]:
    """Строки таблицы «Наименование, Ед., Кол-во» по списку позиций."""
    return [
        {
            "Наименование": name_with_mark(position),
            "Ед.": unit_or_dash(position),
            "Кол-во": format_quantity(position.quantity),
        }
        for position in positions
    ]


def _mismatch_table(report: EvalReport) -> list[dict[str, str]]:
    """Строки таблицы расхождений количеств: эталон против перечня."""
    return [
        {
            "Наименование": name_with_mark(item.gold),
            "Эталон": format_quantity(item.gold.quantity),
            "Перечень": format_quantity(item.pred.quantity),
        }
        for item in report.quantity_mismatches
    ]


def _bench_table(slug: str) -> list[dict[str, str]]:
    """Последние замеры тендера, новые сверху; ошибки журнала не мешают экрану."""
    try:
        rows = [row for row in read_bench_rows() if row.tender == slug]
    except OSError:
        return []
    return [
        {
            "Дата": row.date,
            "Метка": row.tag,
            "Модель": row.model,
            "Полнота": _percent(row.recall) if row.recall is not None else _BLANK,
        }
        for row in rows[-_HISTORY_ROWS:][::-1]
    ]


def compare(slug: str) -> tuple[EvalReport, EvalReport]:
    """Сверить перечень тендера с эталоном и вернуть отчёты до и после правок.

    Загружает эталонный лист и позиции из ``result.json``, применяет правки
    пользователя (если они есть и не устарели) и возвращает пару отчётов
    сверки: ``(до правок, после правок)``. При отсутствии правок или при
    устаревании второй отчёт совпадает с первым (один и тот же объект).

    Args:
        slug: Имя тендера.

    Returns:
        Кортеж ``(before, after)`` — отчёты сверки до и после правок.

    Raises:
        ValueError: Ошибка разбора данных или устаревшие правки.
        OSError: Ошибка чтения файлов.
    """
    positions, edits, stale = open_edits(work_dir(slug))
    gold = load_positions(gold_dir() / f"{slug}{_GOLD_SUFFIX}")
    before = evaluate(
        gold, PositionList(tender=slug, origin="pipeline", positions=positions)
    )
    # Без правок второй расчёт повторил бы первый: экономим секунды.
    if stale or not (edits.rows or edits.added):
        after = before
    else:
        kept, _ = final_positions(positions, edits)
        after = evaluate(
            gold, PositionList(tender=slug, origin="pipeline", positions=kept)
        )
    return before, after


def _run(slug: str, signature: tuple[str, str, str]) -> None:
    """Сверить перечень с эталоном и запомнить отчёты вместе с подписью данных."""
    try:
        before, after = compare(slug)
    except (ValueError, OSError) as error:
        set_error(error)
        return
    st.session_state["quality"] = (signature, before, after)


def _export(slug: str) -> None:
    """Записать журнал правок и запомнить путь к нему."""
    try:
        path = write_feedback(slug)
    except (ValueError, OSError) as error:
        set_error(error)
        return
    st.session_state["feedback-path"] = str(path)


def _report(before: EvalReport, after: EvalReport, slug: str) -> None:
    """Показать метрики, таблицы расхождений и последние замеры тендера."""
    metrics = (
        ("Полнота", before.recall, after.recall),
        ("Точность", before.precision, after.precision),
        ("Количества", before.quantity_accuracy, after.quantity_accuracy),
        ("Единицы", before.unit_accuracy, after.unit_accuracy),
        ("Категории", before.category_accuracy, after.category_accuracy),
    )
    for column, (title, old, new) in zip(st.columns(len(metrics)), metrics):
        column.metric(
            title,
            _percent(new),
            delta=_delta(old, new) if after is not before else None,
        )

    st.write(f"Пропущено: {len(after.missed)}")
    if after.missed:
        st.table(_positions_table(after.missed))

    st.write(f"Лишнее: {len(after.extras)}")
    if after.extras:
        st.table(_positions_table(after.extras))

    st.write(f"Не совпало количество: {len(after.quantity_mismatches)}")
    if after.quantity_mismatches:
        st.table(_mismatch_table(after))

    st.subheader("Последние замеры")
    st.table(_bench_table(slug))


def render(slug: str | None) -> None:
    """Экран «Качество»: расчёт по кнопке и журнал правок."""
    st.header("Качество")
    if not slug:
        return

    work = work_dir(slug)
    if not (work / _RESULT_NAME).is_file():
        st.info("Перечня ещё нет: сначала обработайте тендер.")
        return

    st.button("Выгрузить правки", key="feedback-export", on_click=_export, args=(slug,))
    path = st.session_state.pop("feedback-path", None)
    if path:
        st.success(f"Правки сохранены: {path}")

    gold_path = gold_dir() / f"{slug}{_GOLD_SUFFIX}"
    if not gold_path.is_file():
        st.info("Эталона нет: книга «Расчет» к тендеру не добавлена.")
        return

    try:
        _, edits, _ = open_edits(work)
    except (ValueError, OSError) as error:
        set_error(error)
        return
    signature = (slug, edits.base, edits.model_dump_json())

    st.button("Рассчитать", key="quality-run", on_click=_run, args=(slug, signature))

    stored: tuple[Any, ...] | None = st.session_state.get("quality")
    if stored is None or stored[0] != signature:
        return
    _report(stored[1], stored[2], slug)
