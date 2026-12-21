"""Тесты разбора текстовой части ТЗ: признаки абзацев и сборка кусков."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from docx import Document

from tender.extract.tz_text import (
    build_chunks,
    extract,
    is_candidate,
    is_heading,
    is_list_item,
)
from tender.ingest.inventory import DocumentRecord

# Абзац-кандидат: упоминание поставки с количеством.
_CANDIDATE = "Предусмотреть поставку комплекта ЗИП в количестве 1 компл."


def make_par(text: str, style: str | None = None) -> Any:
    """Абзац-заглушка с текстом и именем стиля."""

    class Par:
        """Минимальная замена ``docx.text.paragraph.Paragraph``."""

        def __init__(self, text: str, style: str | None) -> None:
            self.text = text
            # Разбор читает имя стиля как ``par.style.name``, поэтому стиль
            # отдаётся объектом с атрибутом ``name``.
            self.style = SimpleNamespace(name=style) if style is not None else None

    return Par(text, style)


def make_docx(path: Path, lines: list[tuple[str, str | None]]) -> Path:
    """Создать .docx из пар «текст, стиль» и вернуть путь к нему."""
    doc = Document()
    for text, style in lines:
        doc.add_paragraph(text, style=style)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(path)
    return path


def make_record(path: Path) -> DocumentRecord:
    """Запись описи для файла ``path``."""
    return DocumentRecord(
        path=str(path), ext=path.suffix, size=path.stat().st_size, sha256="0" * 64
    )


@pytest.mark.parametrize(
    "text, style",
    [
        ("1.2.3 Общее требование", None),
        ("2 Раздел", None),
        ("3. Позиции", None),
        ("Заголовок 2", "Heading 2"),
        ("Заголовок раздела", "Заголовок 1"),
    ],
)
def test_is_heading_true(text: str, style: str | None) -> None:
    """Заголовок узнаётся по стилю и по нумерованному тексту."""
    assert is_heading(make_par(text, style))


@pytest.mark.parametrize(
    "text, style",
    [
        ("Монтаж выполнить в соответствии с проектом.", None),
        ("Ключ динамометрический – 1шт;", None),
        ("1.2.3 " + "Очень длинная строка, которая точно не заголовок. " * 4, None),
        ("", None),
    ],
)
def test_is_heading_false(text: str, style: str | None) -> None:
    """Обычный текст, длинная нумерация и пустая строка заголовком не считаются."""
    assert not is_heading(make_par(text, style))


@pytest.mark.parametrize(
    "text, style",
    [
        ("- Кабель силовой ВВГнг 3х2,5", None),
        ("– Труба стальная 25", None),
        ("• Арматура", None),
        ("1) Кран шаровой", None),
        ("2. Задвижка", None),
        ("а) Болт", None),
        ("Кабель", "List Bullet"),
        ("Кабель", "Список абзацев"),
    ],
)
def test_is_list_item_true(text: str, style: str | None) -> None:
    """Пункт списка узнаётся по маркеру или по стилю."""
    assert is_list_item(make_par(text, style))


@pytest.mark.parametrize(
    "text, style",
    [
        ("Монтаж выполнить в соответствии с проектом.", None),
        ("Ключ динамометрический – 1шт;", None),
        ("", None),
    ],
)
def test_is_list_item_false(text: str, style: str | None) -> None:
    """Абзацы без маркера и без стиля списка пунктом не считаются."""
    assert not is_list_item(make_par(text, style))


def test_is_list_item_detects_word_numbering() -> None:
    """Нумерация Word (``pPr.numPr``) распознаётся без маркера в тексте."""
    doc = Document()
    par = doc.add_paragraph("Кабель силовой")
    par._p.get_or_add_pPr().get_or_add_numPr()
    assert is_list_item(par)


@pytest.mark.parametrize(
    "text",
    [
        "Предусмотреть поставку комплекта ЗИП в количестве 1 компл.",
        "Поставка осуществляется силами заказчика.",
        "Ключ динамометрический – 1шт;",
        "В составе поставки: шкаф управления",
        "Запасные части входят в стоимость",
    ],
)
def test_is_candidate_true(text: str) -> None:
    """Формулировки про поставку, ЗИП и количество — кандидаты."""
    assert is_candidate(text)


@pytest.mark.parametrize(
    "text",
    [
        "Монтаж выполнить в соответствии с проектом.",
        "Поставка ЗИП не требуется.",
        "Поставка не предусматривается данным проектом.",
        "",
    ],
)
def test_is_candidate_false(text: str) -> None:
    """Работы без поставки и отрицания кандидатами не считаются."""
    assert not is_candidate(text)


def test_build_chunks_heading_candidate_and_neighbours() -> None:
    """Кусок содержит заголовок, абзац до кандидата и абзац после."""
    chunks = build_chunks(
        [
            make_par("1. Материалы", "Heading 1"),
            make_par("Раздел определяет материалы."),
            make_par(_CANDIDATE),
            make_par("Поставка выполняется одной партией."),
        ]
    )

    assert len(chunks) == 1
    chunk = chunks[0]
    assert chunk.id == "c1"
    assert chunk.section == "1. Материалы"
    assert chunk.first_par == 3
    assert chunk.par_range == (2, 4)
    assert "Раздел определяет материалы." in chunk.text
    assert "Поставка выполняется одной партией." in chunk.text


def test_build_chunks_colon_with_list_is_one_chunk() -> None:
    """«В комплект поставки входят:» со списком даёт один кусок со всеми пунктами."""
    chunks = build_chunks(
        [
            make_par("2. Комплектность", "Heading 2"),
            make_par("В комплект поставки входят:"),
            make_par("- Шкаф управления", "List Bullet"),
            make_par("- Кабель силовой", "List Bullet"),
            make_par("- Задвижка", "List Bullet"),
        ]
    )

    assert len(chunks) == 1
    assert chunks[0].par_range == (2, 5)
    assert "- Задвижка" in chunks[0].text


def test_build_chunks_adjacent_candidates_merge() -> None:
    """Соседние кандидаты одного раздела склеиваются в один кусок."""
    chunks = build_chunks(
        [
            make_par("1. Материалы", "Heading 1"),
            make_par("Поставка кабеля – 100 м;"),
            make_par("Поставка задвижек – 5 шт;"),
        ]
    )

    assert len(chunks) == 1
    assert chunks[0].par_range == (2, 3)
    assert "Поставка кабеля" in chunks[0].text
    assert "Поставка задвижек" in chunks[0].text


def test_build_chunks_different_sections_do_not_merge() -> None:
    """Кандидаты в разных разделах остаются отдельными кусками."""
    chunks = build_chunks(
        [
            make_par("1. Материалы", "Heading 1"),
            make_par("Поставка кабеля – 100 м;"),
            make_par("2. Оборудование", "Heading 1"),
            make_par("Поставка шкафа – 1 компл;"),
        ]
    )

    assert len(chunks) == 2
    assert [chunk.section for chunk in chunks] == ["1. Материалы", "2. Оборудование"]
    assert [chunk.id for chunk in chunks] == ["c1", "c2"]


def test_build_chunks_works_only_gives_nothing() -> None:
    """Абзацы только о работах кусков не дают."""
    chunks = build_chunks(
        [
            make_par("1. Порядок работ", "Heading 1"),
            make_par("Монтаж выполнить в соответствии с проектом."),
            make_par("Пусконаладку провести силами подрядчика."),
        ]
    )

    assert chunks == []


def test_build_chunks_skips_empty_paragraphs() -> None:
    """Пустые абзацы не считаются соседями кандидата."""
    chunks = build_chunks(
        [
            make_par("1. Материалы", "Heading 1"),
            make_par(""),
            make_par(_CANDIDATE),
            make_par(""),
            make_par("Поставка одной партией."),
        ]
    )

    assert len(chunks) == 1
    assert chunks[0].par_range == (3, 5)


def test_build_chunks_truncates_long_text() -> None:
    """Слишком длинный текст куска обрезается до 6000 символов."""
    chunks = build_chunks(
        [
            make_par("1. Материалы", "Heading 1"),
            make_par("Слово " * 5000),
            make_par(_CANDIDATE),
            make_par("Слово " * 5000),
        ]
    )

    assert len(chunks) == 1
    assert len(chunks[0].text) == 6000


def test_extract_without_llm_counts_candidates(tmp_path: Path) -> None:
    """``extract`` без LLM не даёт позиций, но считает куски."""
    path = make_docx(
        tmp_path / "tz.docx",
        [
            ("1. Материалы", "Heading 1"),
            ("Раздел определяет материалы.", None),
            (_CANDIDATE, None),
            ("Поставка выполняется одной партией.", None),
        ],
    )

    result = extract(make_record(path), path)

    assert result.positions == []
    assert result.stats["candidates"] == 1


def test_extract_ignores_tables(tmp_path: Path) -> None:
    """Таблицы не читаются как абзацы: кандидат только в таблице кусков не даёт."""
    doc = Document()
    doc.add_paragraph("1. Материалы", style="Heading 1")
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Наименование"
    table.cell(0, 1).text = _CANDIDATE

    path = tmp_path / "tz.docx"
    doc.save(path)

    result = extract(make_record(path), path)

    assert result.stats["candidates"] == 0
