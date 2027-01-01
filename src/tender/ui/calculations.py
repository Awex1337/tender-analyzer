"""Сводка и сравнение версий на экране документов."""

import re
from pathlib import Path

import streamlit as st

from tender.book_analysis import BookAnalysis
from tender.book_choice import BookState, book_state, choose_book
from tender.book_comparison import Relation
from tender.folder_import import FolderImport
from tender.ui.book_rows import comparison_rows, details
from tender.ui.local_folder import local_mode
from tender.ui.state import set_error
from tender.ui.style import muted, note_box


def load_state(slug: str) -> BookState | None:
    try:
        state = book_state(slug, st.session_state.get("book-state"))
        st.session_state["book-state"] = state
        return state
    except (ValueError, OSError):
        st.warning("Не удалось подтвердить актуальность расчётов. Проверьте сохранённые "
                   "копии и отчёт импорта. Выбор эталона и сверка приостановлены.")
        return None


def _reason(text: str) -> str:
    return re.sub(r" \([A-Za-z]+\)\.$", ".", text)


def _diagnostics(book: BookAnalysis) -> list[str]:
    lines = []
    for sheet in (*book.sheets, *book.possible_materials):
        for issue in sheet.issues:
            place = f", строка {issue.row}" if issue.row else ""
            lines.append(f"{sheet.name}{place} — {_reason(issue.reason)}")
        for issue in sheet.review:
            fields = ", ".join(f"{col}{issue.row} = {value}" for col, _, _, value in issue.cells)
            lines.append(f"{sheet.name}, строка {issue.row} — {issue.reason} {fields}")
        for item in sheet.rows:
            p = item.position
            info = p.sources[0].gold_quantity
            if p.quantity is None or not p.unit_raw or (info and info.warning):
                parts = [details(item)]
                if p.quantity is None:
                    parts.append("Количество неизвестно")
                if not p.unit_raw:
                    parts.append("Нет единицы")
                lines.append(f"{sheet.name}, строка {p.sources[0].row} · {p.name} · "
                             + " · ".join(filter(None, parts)))
    return lines


def _summary(report: FolderImport) -> None:
    muted(f"Документы с площадки — {report.documents}  ·  Файлы расчётов — {len(report.books)}"
          f"  ·  Вариантов для сравнения — {len(report.options)}")
    unknown = sum(len(s.rows) - s.quantities for b in report.books for s in b.sheets)
    excluded = sum(not b.usable and not b.auxiliary for b in report.books)
    warnings = sum(len(s.warnings) for b in report.books for s in b.sheets)
    review = sum(len(s.review) for b in report.books for s in b.sheets)
    if unknown or excluded or warnings or review:
        parts = []
        if unknown:
            parts.append(f"Неизвестных количеств — {unknown}")
        if excluded:
            parts.append(f"Исключено проблемных файлов — {excluded}")
        if review:
            parts.append(f"Замечаний для ручной проверки — {review}")
        if warnings:
            parts.append(f"Предупреждений по ячейкам — {warnings}")
        note_box(". ".join(parts), "Подробности в разделе «Состав расчётов и предупреждения».")
    for warning in report.warnings:
        st.text(warning)


def _files(report: FolderImport) -> None:
    if not report.books:
        return
    with st.expander("Состав расчётов и предупреждения", on_change="rerun") as panel:
        if not panel.open:
            return
        groups = {path: i for i, group in enumerate(report.groups, 1) for path in group}
        rows = []
        for book in sorted(report.books, key=lambda b: groups.get(b.path, len(groups) + 1)):
            total = sum(len(s.rows) for s in book.sheets)
            known = sum(s.quantities for s in book.sheets)
            rows.append({
                "Группа": str(groups.get(book.path, "")), "Файл": str(book.path),
                "Позиций": total, "С количеством": known, "Неизвестно": total - known,
                "Пригодность": _reason(book.exclusion or (
                    "Подходит" if book.comparable else "Требуется ручная проверка"
                )),
            })
        st.dataframe(rows, hide_index=True, alt="Пригодность и заполненность книг по группам")
        muted("Общий номер у нескольких книг означает равнозначность. Книги без номера исключены.")
        for group in report.copies:
            st.text("Точные копии — " + ", ".join(map(str, group)))
        for book in report.books:
            lines = _diagnostics(book)
            if lines:
                st.text(str(book.path))
                st.text("\n".join(lines))


def preview_summary(report: FolderImport) -> None:
    _summary(report)
    if report.selected:
        st.text(f"Автоматический выбор — {report.selected}")
    elif report.options:
        st.info("Расчёты требуют проверки. После импорта можно выбрать эталон.")
    elif report.books:
        st.info("Документы можно импортировать без эталона и позже добавить другую книгу.")
    else:
        st.info("Расчётной книги нет. Документы можно импортировать без эталона.")
    st.text(report.reasons[0])
    muted(f"Посторонние папки и файлы пропущены. Служебных записей — {len(report.service)}.")
    _files(report)


def _compare(report: FolderImport) -> None:
    if len(report.options) < 2:
        return
    paths = list(report.options)
    if len(paths) > 2:
        left, right = st.columns(2)
        a = left.selectbox("Версия для сравнения", paths, format_func=str, key=f"left-{report.slug}")
        others = [p for p in paths if p != a]
        b = right.selectbox("С чем сравнить", others, format_func=str)
    else:
        a, b = paths
    pair = next((p for p in report.pairs if {p.left, p.right} == {a, b}), None)
    if pair is None:
        st.warning("Для этих версий нет сохранённого сравнения.")
        return
    books = {b.path: b for b in report.books}
    with st.container(horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"):
        if pair.relation == Relation.LEFT_CONTAINS:
            st.text(f"«{pair.left}» полностью включает перечень «{pair.right}»")
        elif pair.relation == Relation.RIGHT_CONTAINS:
            st.text(f"«{pair.right}» полностью включает перечень «{pair.left}»")
        else:
            st.text(pair.relation.value)
        only = st.toggle("Показать только различия", value=True, key=f"diff-{report.slug}")
    rows = comparison_rows(pair, books[pair.left], books[pair.right], only)
    if rows:
        st.dataframe(rows, hide_index=True, row_height=54, alt="Состав, количества и источники по версиям",
                     column_config={"Наименование": st.column_config.TextColumn(width=230, pinned=True)})
        muted("Справа указаны листы, строки и пояснения. «Нет пары» — соответствие повторов не доказано.")


def _choose(slug: str, key: str, shown: Path, revision: tuple) -> None:
    if not local_mode():
        return
    # Поле и нажатие могут прийти в одном обновлении. Аргументы кнопки
    # относятся к показанным ранее предупреждениям и подтверждению замены.
    if st.session_state.get(key) != shown:
        set_error("Выбор книги изменился. Ничего не сохранено. Проверьте книгу и подтвердите ещё раз.")
        return
    try:
        with st.spinner("Проверяю книгу и сохраняю эталон…"):
            choose_book(slug, shown, revision)
        st.session_state.pop("quality", None)
        st.session_state.pop(f"change-{slug}", None)
    except ValueError as error:
        set_error(error if type(error) is ValueError else "Не удалось подтвердить состояние расчётов.")
    except Exception:
        set_error("Не удалось сохранить выбор. Проверьте доступ к файлам и резервные копии.")


def current_label(state: BookState) -> str:
    if not state.current:
        return "неподтверждённый эталон"
    if state.uploaded:
        return f"«{state.current}» (загружена отдельно)"
    if state.warning:
        return f"«{state.current}» (источник не подтверждён)"
    return f"«{state.current}» (из папки тендера)"


def _choice(report: FolderImport, state: BookState, active: bool) -> None:
    slug = report.slug
    if not report.options:
        return
    changing = f"change-{slug}"
    if state.ready and not st.session_state.get(changing):
        if len(report.groups) > 1 or state.uploaded or sum(b.usable for b in report.books) > 1:
            if st.button("Изменить выбранный расчёт", disabled=active):
                st.session_state[changing] = True
                st.rerun()
        return
    options = [b.path for b in report.books if b.usable and
               (state.uploaded or not state.ready or b.path != state.current)]
    if not options:
        return
    key = f"reference-book-{slug}"
    path = st.selectbox("Книга для эталона", options, format_func=str, key=key)
    if path not in options:
        st.warning("Выберите книгу из списка и подтвердите выбор.")
        return
    book = next(b for b in report.books if b.path == path)
    if book.sheets[0].review:
        st.warning("Только ручной выбор. Проверьте разделы и дополнительные данные в блоке "
                   "«Состав расчётов и предупреждения». В эталон войдут только извлечённые позиции.")
        first = book.sheets[0].review[0]
        st.text(f"{book.sheets[0].name}, строка {first.row} — {first.reason}")
    if book.sheets[0].warnings or any(r.position.quantity is None for r in book.rows):
        st.warning("Проверьте количества и единицы. Неизвестные значения не засчитаются при сверке.")
    if any(not b.usable and not b.auxiliary for b in report.books):
        st.warning("Исключённые файлы могут содержать часть расчёта. В эталон войдёт только выбранная книга.")
    replacing = bool(state.current or state.warning)
    if replacing:
        st.text(f"Заменить {current_label(state)} на «{path}» из папки тендера? "
                "Прежняя версия сохранится в резервной копии.")
    with st.container(horizontal=True):
        st.button("Подтвердить замену" if replacing else "Выбрать этот расчёт",
                  key=f"choose-{slug}", type="primary", on_click=_choose,
                  args=(slug, key, path, state.revision), disabled=active)
        if st.button("Отложить выбор", key=f"later-{slug}"):
            st.session_state.pop(changing, None)
            st.session_state[f"deferred-{slug}"] = True
            st.rerun()


def render(state: BookState, active: bool) -> None:
    report = state.report
    if not report or not local_mode():
        return
    with st.container(border=True):
        st.subheader("Расчётные книги")
        _summary(report)
        if state.ready:
            method = "вручную" if state.manual else "автоматически"
            st.text(f"Эталон актуален · Выбран {method} — {current_label(state)}")
            if state.uploaded and report.books:
                muted("В сравнении показаны только книги из исходной папки тендера.")
        elif state.warning:
            st.warning(state.warning)
        elif not report.books:
            st.info("Расчётной книги нет. Можно обработать документы без эталона.")
        elif report.options:
            st.info("Эталон не выбран. Можно продолжить обработку документов без него.")
        else:
            st.warning("Нет пригодной книги. Можно обработать документы без эталона.")
        if report.books:
            muted(f"Первоначальная рекомендация — {report.selected or 'автоматического выбора нет'}. "
                  + (report.reasons[0] if report.reasons else ""))
            _files(report)
            deferred = f"deferred-{report.slug}"
            if st.session_state.get(deferred):
                if st.button("Вернуться к сравнению"):
                    st.session_state.pop(deferred)
                    st.rerun()
            else:
                _compare(report)
                _choice(report, state, active)
