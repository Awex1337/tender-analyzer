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
from tender.book_choice import book_state
from tender.books import comparison_books
from tender.config import gold_dir, work_dir
from tender.edited_export import FEEDBACK_NAME, feedback_text, write_feedback
from tender.edits import final_positions, open_edits
from tender.evaluate import EvalReport, QuantityMismatch, evaluate
from tender.full_list import load_full_rows
from tender.hints import Hint, find_hints
from tender.origin import TechFiles, load_tech_files, position_origin
from tender.review import first_source, name_with_mark, source_files, source_place, unit_or_dash
from tender.schema import Position, PositionList, load_positions
from tender.storage_lock import storage_lock
from tender.ui.calculations import load_state
from tender.ui.file_view import download_file
from tender.ui.places import first_place, open_column, open_labels
from tender.ui.rows import format_quantity, in_file, matches, matches_position
from tender.ui.search import file_box, search_box
from tender.ui.state import set_error
from tender.ui.style import muted, page_title
from tender.ui.tabs import remembered_tabs

__all__ = ["compare", "render"]

# Имя файла эталонного листа тендера в каталоге эталонов.
_GOLD_SUFFIX = ".json"

# Имя файла собранного перечня в рабочем каталоге тендера.
_RESULT_NAME = "result.json"

# Сколько последних строк журнала ``bench.csv`` показывает экран.
_HISTORY_ROWS = 10

# Прочерк вместо значения, которого нет.
_BLANK = "—"

# Столбец с кнопкой перехода к документу.
_OPEN = "Документ"

# Подсказка к ненайденной позиции: столбцы и слова, когда похожей строки нет.
_HINT = "Где у программы"
_LIKE = "Похожая строка"
_LIKE_AMOUNT = "Сколько там"
_COMMENT = "Пояснение"
_NO_HINT = "Похожей нет"
_HINT_TEXT = (
    "В столбце «Где у программы» самая похожая строка из прочитанных. «Возможно» значит, что названия "
    "совпали не полностью и строку нужно сверить глазами. На полноту подсказка не влияет."
)

# Ширина столбцов в точках; у пропущенных пояснение видно без прокрутки.
_WIDTHS = {"Наименование": 290, "Ед.": 55, "Файл": 190, "Откуда": 130}
_HINT_WIDTHS = {"Наименование": 235, "Ед.": 50, _HINT: 175, _LIKE: 250, _COMMENT: 300}

# Высота строки: длинное название видно в две строки.
_ROW_HEIGHT = 66


def _percent(value: float) -> str:
    """Доля в виде процента: ``0.833`` -> ``83,3 %``, ``0.8`` -> ``80 %``."""
    return f"{format_quantity(round(value * 100, 1))} %"


def _book_place(position: Position) -> str:
    """Лист и строка книги сметчика."""
    source = first_source(position)
    if source is None:
        return ""
    parts = [f"лист «{source.sheet}»" if source.sheet else ""]
    parts.append(f"строка {source.row}" if source.row is not None else "")
    return ", ".join(part for part in parts if part)


def _amount(position: Position) -> str:
    """Количество с единицей или прочерк."""
    quantity = format_quantity(position.quantity)
    return f"{quantity} {position.unit or ''}".strip() if quantity else _BLANK


def _hint_cells(hint: Hint | None) -> dict[str, str]:
    """Где у программы лежит похожая строка и кнопка перехода к её документу."""
    if hint is None:
        return dict.fromkeys((_HINT, _LIKE, _LIKE_AMOUNT, _OPEN, _COMMENT), "") | {_HINT: _NO_HINT}
    position = hint.row.position
    return {
        _HINT: hint.where,
        _LIKE: name_with_mark(position),
        _LIKE_AMOUNT: _amount(position),
        _OPEN: open_labels([first_place(position, "")])[0],
        _COMMENT: hint.comment,
    }


def _missed_table(positions: list[Position], hints: list[Hint | None]) -> list[dict[str, str]]:
    """Строки, которые есть только в книге, и подсказка к каждой; без подсказок — ``hints`` пуст."""
    rows = [
        {
            "Наименование": name_with_mark(position),
            "В книге": format_quantity(position.quantity) or _BLANK,
            "Ед.": unit_or_dash(position),
        }
        for position in positions
    ]
    for row, hint in zip(rows, hints):
        row.update(_hint_cells(hint))
    for row, position in zip(rows, positions):
        row["Место в книге"] = _book_place(position)
    return rows


def _document_cells(position: Position, tech: TechFiles) -> dict[str, str]:
    """Файл строки перечня, кнопка перехода к нему и место; «Откуда» — если есть с чем сравнить."""
    cells = {
        "Файл": source_files(position),
        _OPEN: open_labels([first_place(position, "")])[0],
    }
    if tech.found:
        cells["Откуда"] = position_origin(position, tech).value
    return cells | {"Место": source_place(first_source(position))}


def _extras_table(positions: list[Position], tech: TechFiles) -> list[dict[str, str]]:
    """Строки, которые есть только в перечне."""
    return [
        {
            "Наименование": name_with_mark(position),
            "В перечне": format_quantity(position.quantity) or _BLANK,
            "Ед.": unit_or_dash(position),
            **_document_cells(position, tech),
        }
        for position in positions
    ]


def _mismatch_table(items: list[QuantityMismatch], tech: TechFiles) -> list[dict[str, str]]:
    """Строки таблицы расхождений количеств: книга против перечня."""
    return [
        {
            "Наименование": name_with_mark(item.gold),
            "В книге": format_quantity(item.gold.quantity) or _BLANK,
            "В перечне": format_quantity(item.pred.quantity) or _BLANK,
            "Ед.": unit_or_dash(item.gold),
            **_document_cells(item.pred, tech),
        }
        for item in items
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


def _hints(slug: str, report: EvalReport) -> list[Hint | None]:
    """Подсказки к ненайденным позициям; если строки не читаются, экран обходится без них."""
    try:
        return find_hints(report.missed, load_full_rows(work_dir(slug)), report.extras)
    except (ValueError, OSError) as error:
        set_error(f"Подсказки к пропущенным позициям недоступны: {error}")
        return []


def _run(slug: str, signature: tuple) -> None:
    """Сверить перечень с эталоном и запомнить отчёты и подсказки вместе с подписью данных."""
    try:
        with storage_lock():
            current = book_state(slug)
            if current.warning or current.revision != signature[-1]:
                raise ValueError("Эталон изменился. Проверьте выбор на экране «Документы».")
            before, after = compare(slug)
    except (ValueError, OSError) as error:
        set_error(error if type(error) is ValueError else "Не удалось проверить эталон и перечень.")
        return
    st.session_state["quality"] = (signature, before, after, _hints(slug, after))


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


def _places_table(
    slug: str,
    key: str,
    rows: list[dict[str, str]],
    positions: list[Position | None],
    widths: dict[str, int] = _WIDTHS,
) -> None:
    """Таблица, из строк которой открывается документ; ``positions`` — строки программы."""
    places = [
        first_place(position, name_with_mark(position)) if position is not None else None
        for position in positions
    ]
    st.dataframe(
        rows,
        hide_index=True,
        key=key,
        row_height=_ROW_HEIGHT,
        column_config={
            **{name: st.column_config.TextColumn(width=width) for name, width in widths.items()},
            **{
                name: st.column_config.TextColumn(width=85, alignment="right")
                for name in ("В книге", "В перечне", _LIKE_AMOUNT)
            },
            _OPEN: open_column(slug, f"{key}-open", places),
        },
    )


def _report(slug: str, before: EvalReport, after: EvalReport, hints: list[Hint | None]) -> None:
    """Показатели и таблицы расхождений."""
    _cards(before, after)
    muted(
        f"Единица измерения совпала у {_percent(after.unit_accuracy)} найденных позиций, "
        f"категория у {_percent(after.category_accuracy)}."
    )
    search, by_file = st.columns([3, 2])
    pred = [*after.extras, *(item.pred for item in after.quantity_mismatches)]
    with search:
        text = search_box("Поиск по названию и марке", f"search-quality-{slug}")
    with by_file:
        file = file_box(
            (source.file for position in pred for source in position.sources),
            f"file-quality-{slug}",
        )
    shown = [number for number, p in enumerate(after.missed) if matches_position(p, text)]
    missed = [after.missed[number] for number in shown]
    likely = [hints[number] for number in shown] if hints else []
    extras = [p for p in after.extras if in_file(p, file) and matches_position(p, text)]
    mismatches = [
        item
        for item in after.quantity_mismatches
        if in_file(item.pred, file)
        and matches(text, name_with_mark(item.gold), name_with_mark(item.pred))
    ]

    tech = load_tech_files(work_dir(slug))
    tab_missed, tab_extras, tab_mismatches = _tabs(after)
    with tab_missed:
        _tab_text("Есть в книге, но программа их не нашла.", len(missed), len(after.missed))
        if missed and likely:
            muted(_HINT_TEXT)
            _places_table(
                slug,
                "quality-missed",
                _missed_table(missed, likely),
                [hint.row.position if hint else None for hint in likely],
                _HINT_WIDTHS,
            )
        elif missed:
            _rows_table(_missed_table(missed, []), ("В книге",))
    with tab_extras:
        _tab_text("Есть в перечне, но в книге таких нет.", len(extras), len(after.extras))
        if extras:
            _places_table(slug, "quality-extras", _extras_table(extras, tech), extras)
    with tab_mismatches:
        _tab_text(
            "Позиция найдена, но количество в книге другое.",
            len(mismatches),
            len(after.quantity_mismatches),
        )
        if mismatches:
            _places_table(
                slug,
                "quality-mismatches",
                _mismatch_table(mismatches, tech),
                [item.pred for item in mismatches],
            )


def _tabs(report: EvalReport) -> list[st.delta_generator.DeltaGenerator]:
    """Вкладки расхождений; открытая запоминается, чтобы вернуться на неё из документа."""
    labels = [
        f"Пропущено: {len(report.missed)}",
        f"Лишнее: {len(report.extras)}",
        f"Не совпало количество: {len(report.quantity_mismatches)}",
    ]
    return remembered_tabs(labels, "quality-tabs")


def _tab_text(text: str, shown: int, total: int) -> None:
    """Что на вкладке и сколько строк видно при поиске."""
    if not total:
        muted("Таких позиций нет.")
    elif not shown:
        muted("По этим условиям здесь ничего нет.")
    else:
        muted(text + (f" Показано строк: {shown} из {total}." if shown < total else ""))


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


@st.cache_data(max_entries=50, show_spinner=False)
def _books(slug: str, gold_mtime: int) -> list[Path]:
    """Файлы книги; ``gold_mtime`` в ключе кэша, чтобы заметить замену книги."""
    return comparison_books(slug)


def _book_buttons(slug: str) -> None:
    """Скачать книгу исходным файлом; если их несколько, кнопки названы по файлам."""
    gold = gold_dir() / f"{slug}{_GOLD_SUFFIX}"
    books = [path for path in _books(slug, gold.stat().st_mtime_ns) if path.is_file()]
    if not books:
        muted("Файла книги в программе нет, сохранились только её строки.")
    for number, path in enumerate(books):
        label = "Скачать книгу «Расчет»" if len(books) == 1 else f"Скачать «{path.name}»"
        download_file(path, f"book-download-{number}", label=label)


def _comparison(slug: str, place: st.delta_generator.DeltaGenerator) -> None:
    """Кнопка сравнения в ``place`` и его результат."""
    state = load_state(slug)
    if state is None:
        return
    if state.warning:
        st.warning(state.warning)
        return
    if not (gold_dir() / f"{slug}{_GOLD_SUFFIX}").is_file():
        st.info("Книга «Расчет» к тендеру не добавлена, сравнить не с чем. Её можно добавить на экране «Документы».")
        return
    with place:
        _book_buttons(slug)
    try:
        _, edits, _ = open_edits(work_dir(slug))
    except (ValueError, OSError) as error:
        st.error(str(error))
        return
    signature = (slug, edits.base, edits.model_dump_json(), state.revision)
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
    _report(slug, *stored[1:])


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
