"""Место прокрутки и высота таблиц: таблица целиком на экране, а после возврата видна та же её часть.

Streamlit сам этого не умеет, поэтому место запоминает небольшой скрипт в браузере.
Он живёт, пока открыта страница. Если после обновления Streamlit разметка изменится,
экраны останутся рабочими, только прокрутка снова будет начинаться сверху.
"""

from __future__ import annotations

import streamlit as st

__all__ = ["keep_scroll", "same_table", "start_run"]

_TABLES_KEY = "scroll-tables"
_RUN_KEY = "scroll-run"

_JS = """
const WAIT = 6000;
const LOWEST = 240;
const BELOW = 18;
const HEADER = 36;
const main = () => document.querySelector('[data-testid="stMain"]');

function tables() {
  const seen = {};
  return [...document.querySelectorAll('[data-testid="stDataFrame"]')].flatMap((table) => {
    const box = table.closest('[class*="st-key-"]');
    const scroller = table.querySelector('.dvn-scroller');
    if (!box || !scroller || !scroller.clientHeight) return [];
    let key = [...box.classList].find((name) => name.startsWith('st-key-')).slice(7);
    // Под одним ключом бывает несколько таблиц, например на вкладке.
    seen[key] = (seen[key] ?? 0) + 1;
    if (seen[key] > 1) key = `${key}:${seen[key]}`;
    return [{ key, scroller }];
  });
}

// Таблица занимает остаток экрана, поэтому её полоса прокрутки вправо всегда видна.
function fit(keys) {
  const page = main();
  const table = tables().find(({ key }) => keys.includes(key));
  if (!page || !table) return;
  const top = table.scroller.getBoundingClientRect().top - page.getBoundingClientRect().top + page.scrollTop;
  const height = Math.max(LOWEST, Math.floor(page.clientHeight - top - BELOW));
  document.documentElement.style.setProperty('--tender-table', `${height}px`);
}

function setup() {
  if (window.__tenderScroll) return window.__tenderScroll;
  const memory = { page: null, pages: {}, tables: {}, rows: {}, fitted: [], data: null, task: 0, header: 0 };
  // Уйти с экрана можно только нажатием, поэтому место запоминается перед каждым.
  const save = () => {
    memory.task += 1;
    if (memory.page !== null && main()) memory.pages[memory.page] = main().scrollTop;
    for (const { scroller } of tables()) {
      if (scroller.tenderTable) {
        memory.tables[scroller.tenderTable] = [scroller.scrollTop, scroller.scrollLeft];
      }
    }
  };
  const moved = () => {
    memory.task += 1;
    for (const { key, scroller } of tables()) scroller.tenderTable = memory.data.tables[key]?.id ?? key;
  };
  document.addEventListener('pointerdown', save, true);
  document.addEventListener('keydown', save, true);
  // Человек прокручивает сам: не мешать ему.
  document.addEventListener('wheel', moved, { capture: true, passive: true });
  document.addEventListener('touchmove', moved, { capture: true, passive: true });
  // После нажатия на заголовок столбца таблица получила бы фокус и сама выбрала бы первую видимую ячейку.
  document.addEventListener('pointerdown', (event) => {
    const scroller = event.target.closest?.('[data-testid="stDataFrame"]')?.querySelector('.dvn-scroller');
    memory.header = scroller && event.clientY - scroller.getBoundingClientRect().top < HEADER ? Date.now() : 0;
  }, true);
  document.addEventListener('focusin', (event) => {
    if (Date.now() - memory.header < 1000 && event.target.closest?.('[data-testid="stDataFrame"]')) {
      event.stopImmediatePropagation();
    }
  }, true);
  // Меню слева скрыли или открыли: высота над таблицей другая.
  document.addEventListener('pointerup', () => setTimeout(() => fit(memory.fitted), 500), true);
  // Окно строки, закрываясь, вернуло бы фокус таблице, а она сама выбрала бы ячейку и открыла окно снова.
  document.addEventListener('pointerup', (event) => {
    const table = event.target.closest?.('[data-testid="stDataFrame"]');
    const key = table?.closest('[class*="st-key-"]')?.className ?? '';
    if (memory.fitted.some((name) => key.includes(`st-key-${name}`))) {
      setTimeout(() => {
        if (table.contains(document.activeElement)) document.activeElement.blur();
      }, 80);
    }
  }, true);
  window.addEventListener('resize', () => fit(memory.fitted));
  window.__tenderScroll = memory;
  return memory;
}

export default function ({ data }) {
  const memory = setup();
  const entered = memory.page !== data.page;
  memory.page = data.page;
  memory.data = data;
  memory.fitted = Object.keys(data.tables);
  const task = ++memory.task;
  const until = Date.now() + WAIT;
  const target = memory.pages[data.page] ?? 0;
  let pageDone = !entered;

  // Открытую строку сменили в окне: после него она должна быть видна.
  const show = (scroller, id, row, count) => {
    if (row === null || row === undefined || memory.rows[id] === row) return;
    const known = id in memory.rows;
    memory.rows[id] = row;
    if (!known) return;
    const height = (scroller.scrollHeight - HEADER) / count;
    const top = row * height;
    const bottom = top + height + HEADER - scroller.clientHeight;
    if (scroller.scrollTop > top) scroller.scrollTop = top;
    else if (scroller.scrollTop < bottom) scroller.scrollTop = bottom;
  };

  const step = () => {
    if (memory.task !== task) return;
    fit(memory.fitted);
    for (const { key, scroller } of tables()) {
      const { id, row, count } = data.tables[key] ?? { id: key };
      if (scroller.tenderTable === id) {
        show(scroller, id, row, count);
        continue;
      }
      const [top, left] = memory.tables[id] ?? [0, 0];
      if (top || left) {
        scroller.scrollTop = top;
        scroller.scrollLeft = left;
        if (Math.abs(scroller.scrollTop - top) > 2 && Date.now() < until) continue;
      }
      scroller.tenderTable = id;
      show(scroller, id, row, count);
    }
    if (!pageDone && main()) {
      main().scrollTop = target;
      pageDone = Math.abs(main().scrollTop - target) <= 2;
    }
    // Таблицы и картинки появляются не сразу, поэтому проверка повторяется.
    if (Date.now() < until) setTimeout(step, 60);
  };
  step();
}
"""


def start_run() -> None:
    """Начать сбор таблиц экрана. Вызывать до его отрисовки."""
    st.session_state[_TABLES_KEY] = {}
    st.session_state[_RUN_KEY] = st.session_state.get(_RUN_KEY, 0) + 1


def same_table(key: str, ident: str, count: int, row: int | None = None) -> None:
    """Таблица ``key`` показывает то же, что прежняя с тем же ``ident``: место прокрутки общее.

    Нужно таблицам, ключ которых меняется при каждой правке. ``count`` — сколько в ней
    строк, ``row`` — номер открытой: когда она меняется, таблица прокручивается к ней, если строки не видно.
    """
    st.session_state[_TABLES_KEY][key] = {"id": ident, "row": row, "count": count}


def keep_scroll(page: str) -> None:
    """Запоминать и возвращать прокрутку страницы ``page`` и её таблиц. Вызывать последней."""
    component = st.components.v2.component("tender_scroll", js=_JS)
    component(
        key="keep-scroll",
        height=0,
        data={
            "page": page,
            "tables": st.session_state[_TABLES_KEY],
            # Номер запуска меняется, иначе скрипт не заметил бы новых таблиц.
            "run": st.session_state[_RUN_KEY],
        },
    )
