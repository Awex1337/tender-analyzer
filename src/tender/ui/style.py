"""Оформление экранов: стили поверх темы и общие мелкие элементы.

Стили привязаны к ключам контейнеров (Streamlit добавляет их классом
``st-key-…``). Если после обновления Streamlit стиль перестанет подходить,
экраны останутся рабочими, изменится только вид.
"""

from __future__ import annotations

import html

import streamlit as st

__all__ = ["OPENED_COLOR", "XLSX_MIME", "apply_style", "count_text", "muted", "note_box", "page_title"]

# Фон открытой строки таблицы.
OPENED_COLOR = "#263a5e"

# MIME-тип книги Excel.
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

_CSS = """
<style>
/* Сверху лежит полоса Streamlit. Пока меню открыто, она пустая, а при скрытом закрыла бы кнопки экрана. */
[data-testid="stMainBlockContainer"] {padding: 4rem 1.5rem 1rem 2rem; max-width: 1700px;}
@media (min-width: 769px) {
  .stApp:has([data-testid="stSidebar"][data-collapsed="false"]) [data-testid="stMainBlockContainer"] {padding-top: 1.5rem;}
}
[data-testid="stSidebarUserContent"] .st-key-menu {gap: .25rem;}
.st-key-menu button {justify-content: flex-start; min-height: 3rem; padding: 0 1rem;
  border: 0; font-size: 1rem;}
.st-key-menu button > div {justify-content: flex-start;}
.st-key-menu button[kind="tertiary"] {background: transparent;}
.st-key-menu button[kind="tertiary"]:hover {background: #2b2a25; color: inherit;}
.st-key-menu button[kind="secondary"] {background: #3a372f;}
.st-key-menu button[kind="secondary"] p {font-weight: 600;}
[class*="st-key-table-"] {background: #1f1e1a; gap: .5rem;}
[class*="st-key-row-"] {border-top: 1px solid #35332c; padding-top: .5rem;}
.st-key-table-trash .st-key-row-trash-0 {border-top: 0; padding-top: 0;}
[class*="st-key-danger-"] button, [class*="st-key-danger-"] button:hover {color: #ff8f85;}
.st-key-toolbar {background: #2b2a25; border-radius: .6rem; padding: .4rem .4rem .4rem 1.2rem;}
/* Высоту считает скрипт из ui/scroll.py, чтобы нижний край таблицы был на экране. */
[class*="st-key-positions-"] .stDataFrameResizable, [class*="st-key-full-table-"] .stDataFrameResizable
  {max-height: var(--tender-table, calc(100vh - 22rem)) !important;}
[class*="st-key-link-"] button, .st-key-positions-notes button, .st-key-positions-lost button {color: #a9c7ff; min-height: 0; padding: 0;}
/* Встроенные значки таблицы закрывали бы кнопки над ней. */
[class*="st-key-positions-"] [data-testid="stElementToolbar"], [class*="st-key-full-table-"] [data-testid="stElementToolbar"] {display: none;}
.st-key-filter-check p {white-space: normal;}
.ta-snippet {background: #f3f0e8; color: #171612; border-radius: .6rem; padding: .8rem 1rem;
  overflow-wrap: anywhere; white-space: pre-wrap;}
.ta-metric {font-size: 2rem; font-weight: 700; line-height: 1.3;}
.ta-amount {text-align: right; white-space: nowrap;}
.ta-muted {color: #b3aea0; font-size: .9rem;}
.ta-note {color: #f7d98b; font-size: .9rem;}
.ta-name {font-weight: 600; overflow-wrap: anywhere;}
.ta-date {white-space: nowrap; font-size: .9rem;}
.ta-file {overflow-wrap: anywhere;}
.ta-box {background: #3d3018; color: #fbe3a6; border-radius: .6rem; padding: .9rem 1.2rem;}
.ta-step {display: flex; justify-content: space-between; padding: .7rem .2rem;}
.ta-step + .ta-step {border-top: 1px solid #35332c;}
.ta-step.now {font-weight: 600;}
.ta-step .done {color: #8fd6a4;}
.ta-step .bad {color: #ff8f85;}
.ta-step .wait {color: #b3aea0;}
[data-testid="stFileUploaderDropzoneInstructions"] {display: none;}
[data-testid="stFileUploaderDropzone"] button p {font-size: 0;}
[data-testid="stFileUploaderDropzone"] button p::after {content: "Выбрать"; font-size: 1rem;}
</style>
"""


def apply_style() -> None:
    """Подключить стили приложения."""
    st.html(_CSS)


def page_title(text: str, key: str) -> st.delta_generator.DeltaGenerator:
    """Заголовок экрана; возвращает место справа для главных кнопок."""
    with st.container(
        horizontal=True,
        horizontal_alignment="distribute",
        vertical_alignment="center",
        key=f"title-{key}",
    ):
        st.header(text, width="content")
        return st.container(horizontal=True, width="content")


def muted(text: str) -> None:
    """Второстепенный текст серым."""
    st.html(f'<div class="ta-muted">{html.escape(text)}</div>')


def note_box(title: str, text: str = "") -> None:
    """Жёлтая плашка: на что обратить внимание."""
    body = f"<div>{html.escape(text)}</div>" if text else ""
    st.html(f'<div class="ta-box"><b>{html.escape(title)}</b>{body}</div>')


def count_text(number: int, one: str, few: str, many: str) -> str:
    """Число со словом в нужной форме: 1 файл, 2 файла, 5 файлов."""
    tail = number % 100
    if 11 <= tail <= 14:
        word = many
    else:
        word = {1: one, 2: few, 3: few, 4: few}.get(number % 10, many)
    return f"{number} {word}"
