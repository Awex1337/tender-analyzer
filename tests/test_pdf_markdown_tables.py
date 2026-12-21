"""Тесты разбора таблиц из текста Markdown: синтетические строки с ``|``."""

from __future__ import annotations

from tender.pdf.table import RawTable, markdown_tables

# Текст с двумя таблицами и обычным текстом между ними.
_TWO_TABLES = """\
Спецификация оборудования
| № | Наименование | Кол-во | Ед. изм. |
|---|:---|:---:|---:|
| 1 | Шкаф ВРУ-1 | 2 | шт. |
| 2 | Кабель ВВГнг 3x6 | 150 | м |

Примечание: позиции от заказчика.

| № | Наименование | Количество |
| 1 | Блок питания | 4 |
"""


def test_two_tables_split_by_text() -> None:
    """Текст между таблицами разрывает их на две отдельные таблицы."""
    tables = markdown_tables(_TWO_TABLES)

    assert len(tables) == 2
    assert tables[0].header == ["№", "Наименование", "Кол-во", "Ед. изм."]
    assert tables[1].header == ["№", "Наименование", "Количество"]


def test_separator_line_is_skipped() -> None:
    """Строка-разделитель ``|---|:--:|`` не попадает в строки таблицы."""
    table = markdown_tables(_TWO_TABLES)[0]

    assert table.rows == [
        ["1", "Шкаф ВРУ-1", "2", "шт."],
        ["2", "Кабель ВВГнг 3x6", "150", "м"],
    ]


def test_roles_of_header_spellings() -> None:
    """Заголовки «Кол-во», «Ед. изм.» и «Количество» дают те же роли."""
    first, second = markdown_tables(_TWO_TABLES)

    assert first.roles == {"name": 1, "qty": 2, "unit": 3}
    assert second.roles == {"name": 1, "qty": 2}


def test_block_without_needed_headers_is_skipped() -> None:
    """Блок без ячеек «наимен» и «кол» таблицей не считается."""
    text = "| A | B |\n| 1 | 2 |\n\n| Наименование | Кол-во |\n| Шкаф | 1 |\n"

    tables = markdown_tables(text)

    assert len(tables) == 1
    assert tables[0].header == ["Наименование", "Кол-во"]


def test_ragged_rows_are_padded_and_truncated() -> None:
    """Строки короче заголовка дополняются пустыми ячейками, строки длиннее обрезаются."""
    text = "| Наименование | Кол-во | Ед. изм. |\n| Шкаф |\n| Кабель | 5 | м | лишнее |\n"

    table = markdown_tables(text)[0]

    assert table.rows == [["Шкаф", "", ""], ["Кабель", "5", "м"]]


def test_caption_is_nearest_line_above() -> None:
    """Подпись — ближайшая непустая строка не-таблица над блоком."""
    table = markdown_tables("Таблица 3 — кабель\n\n| Наименование | Кол-во |\n| Кабель | 10 |\n")[
        0
    ]

    assert table.caption == "Таблица 3 — кабель"


def test_caption_is_empty_without_text_above() -> None:
    """Блок в начале текста остаётся без подписи."""
    table = markdown_tables("| Наименование | Кол-во |\n| Кабель | 10 |\n")[0]

    assert table.caption == ""


def test_table_fields_for_markdown() -> None:
    """У таблицы из Markdown нет страницы и разрывов, колонки заданы линиями."""
    table = markdown_tables(_TWO_TABLES)[0]

    assert isinstance(table, RawTable)
    assert table.page == 0
    assert table.ruled is True
    assert table.row_gaps == []
    assert table.caption == "Спецификация оборудования"
