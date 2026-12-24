"""Экран «Качество»: сравнение собранного перечня с книгой сметчика по кнопке.

Сверка занимает секунды, поэтому она выполняется только по нажатию кнопки
``Сравнить``: результат кладётся в ``st.session_state`` вместе с подписью
исходных данных, а показывается лишь пока подпись не изменилась.
"""

from __future__ import annotations

import html
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import streamlit as st

from tender.bench import CSV_HEADER, BenchRow, read_bench_rows
from tender.config import gold_dir, work_dir
from tender.edited_export import FEEDBACK_NAME, feedback_text, write_feedback
from tender.edits import final_positions, open_edits
from tender.evaluate import EvalReport, evaluate
from tender.review import name_with_mark, unit_or_dash
from tender.schema import Position, PositionList, load_positions
from tender.ui.rows import format_quantity
from tender.ui.state import set_error
from tender.ui.style import muted, page_title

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
    """Доля в виде процента: ``0.833`` -> ``83,3 %``, ``0.8`` -> ``80 %``."""
    return f"{format_quantity(round(value * 100, 1))} %"


def _positions_table(
    positions: list[Position], *, in_book: bool
) -> list[dict[str, str]]:
    """Строки таблицы пропущенных (есть только в книге) или лишних (только в перечне)."""
    rows = []
    for position in positions:
        quantity = format_quantity(position.quantity) or _BLANK
        rows.append(
            {
                "Наименование": name_with_mark(position),
                "Ед.": unit_or_dash(position),
                "В книге": quantity if in_book else _BLANK,
                "В перечне": _BLANK if in_book else quantity,
            }
        )
    return rows


def _mismatch_table(report: EvalReport) -> list[dict[str, str]]:
    """Строки таблицы расхождений количеств: книга против перечня."""
    return [
        {
            "Наименование": name_with_mark(item.gold),
            "Ед.": unit_or_dash(item.gold),
            "В книге": format_quantity(item.gold.quantity) or _BLANK,
            "В перечне": format_quantity(item.pred.quantity) or _BLANK,
        }
        for item in report.quantity_mismatches
    ]


def _bench_date(text: str) -> str:
    """Дата замера ``20261224-142000`` в обычном виде; непонятная остаётся как есть."""
    try:
        return f"{datetime.strptime(text, '%Y%m%d-%H%M%S'):%d.%m.%Y %H:%M}"
    except ValueError:
        return text


def _bench_precision(row: BenchRow) -> str:
    """Точность замера; пустая или испорченная ячейка — прочерк."""
    try:
        return _percent(float(dict(zip(CSV_HEADER, row.values))["precision"]))
    except (KeyError, ValueError):
        return _BLANK


def _bench_table(slug: str) -> list[dict[str, str]]:
    """Последние замеры тендера, новые сверху; ошибки журнала не мешают экрану."""
    try:
        rows = [row for row in read_bench_rows() if row.tender == slug]
    except OSError:
        return []
    return [
        {
            "Дата": _bench_date(row.date),
            "Версия": row.tag,
            "Полнота": _percent(row.recall) if row.recall is not None else _BLANK,
            "Точность": _bench_precision(row),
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
    if stale or not (edits.rows or any(not item.deleted for item in edits.added)):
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


def _open_folder(path: Path) -> None:
    """Открыть папку в проводнике: программа и браузер работают на одном компьютере."""
    if sys.platform == "win32":
        os.startfile(path)
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)])


def _open_journal(slug: str) -> None:
    """Обновить журнал правок и показать его в папке."""
    try:
        _open_folder(write_feedback(slug).parent)
    except (ValueError, OSError) as error:
        set_error(error)


def _cards(before: EvalReport, after: EvalReport) -> None:
    """Три показателя с пояснением; если были правки, видно и значение до них."""
    exact = round(after.quantity_accuracy * after.gold_count)
    cards = (
        (
            "Полнота",
            before.recall,
            after.recall,
            f"Найдено позиций: {after.matched} из {after.gold_count}, которые есть в книге",
        ),
        (
            "Точность",
            before.precision,
            after.precision,
            f"Верных строк перечня: {after.matched} из {after.pred_count}, лишних: {after.extra}",
        ),
        (
            "Количества",
            before.quantity_accuracy,
            after.quantity_accuracy,
            f"Количество совпало у {exact} из {after.gold_count} позиций книги",
        ),
    )
    with st.container(border=True, key="table-metrics"):
        for column, (title, old, new, text) in zip(st.columns(len(cards), border=False), cards):
            changed = f"Без ваших правок {_percent(old)}" if _percent(old) != _percent(new) else ""
            column.html(
                f'<div class="ta-name">{title}</div><div class="ta-metric">{_percent(new)}</div>'
                f'<div class="ta-muted">{html.escape(text)}</div>'
                f'<div class="ta-muted">{changed}</div>'
            )


def _rows_table(rows: list[dict[str, str]], right: tuple[str, ...]) -> None:
    """Таблица без выбора строк; числа прижаты вправо."""
    st.dataframe(
        rows,
        hide_index=True,
        column_config={
            name: st.column_config.TextColumn(alignment="right") for name in right
        },
    )


def _report(before: EvalReport, after: EvalReport) -> None:
    """Показатели и таблицы расхождений."""
    _cards(before, after)
    muted(
        f"Единица измерения совпала у {_percent(after.unit_accuracy)} найденных позиций, "
        f"категория у {_percent(after.category_accuracy)}."
    )
    tables = (
        (
            "Пропущено",
            "Есть в книге, но программа их не нашла.",
            _positions_table(after.missed, in_book=True),
        ),
        (
            "Лишнее",
            "Есть в перечне, но в книге таких нет.",
            _positions_table(after.extras, in_book=False),
        ),
        (
            "Не совпало количество",
            "Позиция найдена, но количество в книге другое.",
            _mismatch_table(after),
        ),
    )
    tabs = st.tabs([f"{title}: {len(rows)}" for title, _, rows in tables])
    for tab, (_, text, rows) in zip(tabs, tables):
        with tab:
            muted(text if rows else "Таких позиций нет.")
            if rows:
                _rows_table(rows, ("В книге", "В перечне"))


def _history(slug: str) -> None:
    """Последние замеры тендера из журнала ``bench.csv``."""
    rows = _bench_table(slug)
    if rows:
        st.subheader("Последние сравнения")
        _rows_table(rows, ("Полнота", "Точность"))


def _developer(slug: str) -> None:
    """Журнал правок: сметчику не нужен, поэтому свёрнут."""
    with st.expander("Для разработчика"):
        st.markdown("**Журнал моих правок**")
        st.write(
            "Что было в строке и что стало. По нему видно, где ошибаются правила. "
            "Записывается сам, выгружать ничего не нужно."
        )
        try:
            text = feedback_text(slug)
        except (ValueError, OSError) as error:
            st.info(f"Журнал сейчас недоступен: {error}")
            return
        if not text:
            muted("Правок пока нет.")
            return
        with st.container(horizontal=True):
            st.button(
                "Открыть папку журнала", key="feedback-open", on_click=_open_journal, args=(slug,)
            )
            st.download_button(
                "Скачать журнал",
                text,
                file_name=f"{slug}-{FEEDBACK_NAME}",
                mime="application/x-ndjson",
                key="feedback-download",
                on_click="ignore",
            )


def _comparison(slug: str, place: st.delta_generator.DeltaGenerator) -> None:
    """Кнопка сравнения в ``place`` и его результат."""
    if not (gold_dir() / f"{slug}{_GOLD_SUFFIX}").is_file():
        st.info("Книга «Расчет» к тендеру не добавлена, сравнить не с чем. Её можно добавить на экране «Документы».")
        return
    try:
        _, edits, _ = open_edits(work_dir(slug))
    except (ValueError, OSError) as error:
        st.error(str(error))
        return
    signature = (slug, edits.base, edits.model_dump_json())
    stored = st.session_state.get("quality")
    same_tender = stored is not None and stored[0][0] == slug
    with place:
        st.button(
            "Сравнить заново" if same_tender else "Сравнить",
            key="quality-run",
            type="primary",
            on_click=_run,
            args=(slug, signature),
        )
    if not same_tender:
        return
    if stored[0] != signature:
        st.info("Перечень изменился. Нажмите «Сравнить заново».")
        return
    _report(stored[1], stored[2])


def render(slug: str | None) -> None:
    """Экран «Качество»: сравнение с книгой, прошлые замеры и журнал правок."""
    place = page_title("Качество", "quality")
    if not slug or not (work_dir(slug) / _RESULT_NAME).is_file():
        st.info("Перечня ещё нет: сначала обработайте тендер.")
        return
    st.write("Программа сравнивает свой перечень с книгой «Расчет», которую составил сметчик.")
    _comparison(slug, place)
    _history(slug)
    _developer(slug)
