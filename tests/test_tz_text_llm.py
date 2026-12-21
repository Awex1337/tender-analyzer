"""Тесты разбора текстовой части ТЗ через LLM: проверки ответов и отсев дублей."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from docx import Document

from tender.extract.tz_text import drop_table_duplicates, extract
from tender.ingest.inventory import DocumentRecord
from tender.llm.client import LLMResponseError, LLMUnavailable, PromptTooLarge
from tender.schema import Position, SourceRef

# Кусок с ЗИП: количество и единица измерения есть в тексте.
_ZIP_LINE = "Предусмотреть поставку комплекта ЗИП в количестве 1 компл."

# Кусок с поставкой силами заказчика.
_CUSTOMER_LINE = "Поставка шкафа управления осуществляется силами заказчика."

# Кусок со списком комплектации.
_LIST_HEAD = "В комплект поставки входят:"
_LIST_ITEMS = ("- Шкаф управления ЩУ-1", "- Кабель силовой ВВГнг 3х2,5", "- Задвижка клиновая")


class FakeLLM:
    """Клиент, отвечающий заготовленным JSON и пишущий число вызовов."""

    def __init__(self, items: list[dict[str, Any]] | None = None, error: Exception | None = None) -> None:
        self.items = items or []
        self.error = error
        self.calls = 0

    def extract_json(
        self, system: str, user: str, schema: dict, model_cls: type
    ) -> Any:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return model_cls.model_validate({"items": self.items})


def make_docx(path: Path, lines: list[tuple[str, str | None]]) -> Path:
    """Создать .docx из пар «текст, стиль» и вернуть путь к нему."""
    doc = Document()
    for text, style in lines:
        doc.add_paragraph(text, style=style)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(path)
    return path


def make_record(path: Path) -> DocumentRecord:
    """Запись описи документа для файла ``path``."""
    return DocumentRecord(
        path=str(path), ext=path.suffix, size=path.stat().st_size, sha256="0" * 64
    )


def make_position(name: str, file: str) -> Position:
    """Позиция с одним источником: файл документа и наименование."""
    return Position(name=name, sources=[SourceRef(file=file)])


def test_llm_gives_position_with_quantity(tmp_path: Path) -> None:
    """Позиция из куска с ЗИП получает количество и единицу из текста."""
    path = make_docx(tmp_path / "tz.docx", [("1. Материалы", "Heading 1"), (_ZIP_LINE, None)])
    llm = FakeLLM(
        [
            {
                "chunk_id": "c1",
                "positions": [
                    {
                        "name": "Комплект ЗИП",
                        "mark": None,
                        "quantity": 1,
                        "unit": "компл",
                        "customer_supplied": False,
                    }
                ],
            }
        ]
    )

    result = extract(make_record(path), path, llm)

    assert result.stats["candidates"] == 1
    assert result.stats["llm_calls"] == 1
    assert len(result.positions) == 1
    position = result.positions[0]
    assert position.name == "Комплект ЗИП"
    assert position.quantity == 1
    assert position.unit == "компл"
    assert position.confidence == 0.6
    assert position.section == "1. Материалы"
    assert position.sources[0].file == str(path)
    assert position.sources[0].row == 2


def test_customer_supplied_kept_when_chunk_mentions_customer(tmp_path: Path) -> None:
    """Флаг поставки заказчика сохраняется, если он есть в тексте куска."""
    path = make_docx(
        tmp_path / "tz.docx", [("1. Поставка", "Heading 1"), (_CUSTOMER_LINE, None)]
    )
    llm = FakeLLM(
        [
            {
                "chunk_id": "c1",
                "positions": [
                    {
                        "name": "Шкаф управления",
                        "mark": None,
                        "quantity": None,
                        "unit": None,
                        "customer_supplied": True,
                    }
                ],
            }
        ]
    )

    result = extract(make_record(path), path, llm)

    assert result.positions[0].customer_supplied is True


def test_customer_supplied_reset_without_customer_word(tmp_path: Path) -> None:
    """Без слова «заказчик» в куске флаг поставки сбрасывается."""
    path = make_docx(tmp_path / "tz.docx", [("1. Поставка", "Heading 1"), (_ZIP_LINE, None)])
    llm = FakeLLM(
        [
            {
                "chunk_id": "c1",
                "positions": [
                    {
                        "name": "Комплект ЗИП",
                        "mark": None,
                        "quantity": 1,
                        "unit": "компл",
                        "customer_supplied": True,
                    }
                ],
            }
        ]
    )

    result = extract(make_record(path), path, llm)

    assert result.positions[0].customer_supplied is False


def test_invented_name_is_dropped(tmp_path: Path) -> None:
    """Наименование, которого нет в тексте куска, отбрасывается."""
    path = make_docx(tmp_path / "tz.docx", [("1. Материалы", "Heading 1"), (_ZIP_LINE, None)])
    llm = FakeLLM(
        [
            {
                "chunk_id": "c1",
                "positions": [
                    {
                        "name": "Насос центробежный",
                        "mark": None,
                        "quantity": None,
                        "unit": None,
                        "customer_supplied": False,
                    }
                ],
            }
        ]
    )

    result = extract(make_record(path), path, llm)

    assert result.positions == []
    assert result.stats["dropped"] == 1
    assert any("не найдена в тексте куска" in warning for warning in result.warnings)


def test_quantity_absent_in_chunk_gives_none_and_penalty(tmp_path: Path) -> None:
    """Количество, которого нет в тексте куска, обнуляется со штрафом к confidence."""
    path = make_docx(tmp_path / "tz.docx", [("1. Материалы", "Heading 1"), (_ZIP_LINE, None)])
    llm = FakeLLM(
        [
            {
                "chunk_id": "c1",
                "positions": [
                    {
                        "name": "Комплект ЗИП",
                        "mark": None,
                        "quantity": 7,
                        "unit": "компл",
                        "customer_supplied": False,
                    }
                ],
            }
        ]
    )

    result = extract(make_record(path), path, llm)

    assert result.positions[0].quantity is None
    assert result.positions[0].confidence == pytest.approx(0.4)


def test_work_name_is_dropped(tmp_path: Path) -> None:
    """Наименование с признаком работы отбрасывается и считается отброшенным."""
    path = make_docx(tmp_path / "tz.docx", [("1. Материалы", "Heading 1"), (_ZIP_LINE, None)])
    llm = FakeLLM(
        [
            {
                "chunk_id": "c1",
                "positions": [
                    {
                        "name": "Монтаж комплекта ЗИП",
                        "mark": None,
                        "quantity": 1,
                        "unit": "компл",
                        "customer_supplied": False,
                    }
                ],
            }
        ]
    )

    result = extract(make_record(path), path, llm)

    assert result.positions == []
    assert result.stats["dropped"] == 1
    assert any("работа или услуга" in warning for warning in result.warnings)


def test_unknown_chunk_id_is_dropped(tmp_path: Path) -> None:
    """Ответ по неизвестному куску отбрасывается с предупреждением."""
    path = make_docx(tmp_path / "tz.docx", [("1. Материалы", "Heading 1"), (_ZIP_LINE, None)])
    llm = FakeLLM(
        [
            {
                "chunk_id": "c9",
                "positions": [
                    {
                        "name": "Комплект ЗИП",
                        "mark": None,
                        "quantity": 1,
                        "unit": "компл",
                        "customer_supplied": False,
                    }
                ],
            }
        ]
    )

    result = extract(make_record(path), path, llm)

    assert result.positions == []
    assert any("неизвестный кусок" in warning for warning in result.warnings)


def test_list_chunk_gives_several_positions(tmp_path: Path) -> None:
    """Кусок со списком комплектации даёт несколько позиций."""
    path = make_docx(
        tmp_path / "tz.docx",
        [("2. Комплектность", "Heading 2"), (_LIST_HEAD, None)]
        + [(item, "List Bullet") for item in _LIST_ITEMS],
    )
    llm = FakeLLM(
        [
            {
                "chunk_id": "c1",
                "positions": [
                    {"name": "Шкаф управления ЩУ-1", "mark": "ЩУ-1", "quantity": None, "unit": None, "customer_supplied": False},
                    {"name": "Кабель силовой ВВГнг 3х2,5", "mark": None, "quantity": None, "unit": None, "customer_supplied": False},
                    {"name": "Задвижка клиновая", "mark": None, "quantity": None, "unit": None, "customer_supplied": False},
                ],
            }
        ]
    )

    result = extract(make_record(path), path, llm)

    assert len(result.positions) == 3
    assert result.positions[0].section == "2. Комплектность"


@pytest.mark.parametrize(
    "error",
    [
        LLMUnavailable("модель недоступна"),
        PromptTooLarge("промпт слишком большой"),
        LLMResponseError("модель вернула некорректный ответ"),
    ],
)
def test_llm_error_gives_warning(tmp_path: Path, error: Exception) -> None:
    """Ошибка LLM даёт предупреждение и не ломает разбор."""
    path = make_docx(tmp_path / "tz.docx", [("1. Материалы", "Heading 1"), (_ZIP_LINE, None)])
    llm = FakeLLM(error=error)

    result = extract(make_record(path), path, llm)

    assert result.positions == []
    assert result.stats["candidates"] == 1
    assert any("LLM не разобрал куски текста ТЗ" in warning for warning in result.warnings)


def test_extract_without_llm_gives_no_positions(tmp_path: Path) -> None:
    """Без LLM позиций нет, но число кандидатов считается."""
    path = make_docx(tmp_path / "tz.docx", [("1. Материалы", "Heading 1"), (_ZIP_LINE, None)])

    result = extract(make_record(path), path)

    assert result.positions == []
    assert result.stats["candidates"] > 0
    assert result.stats["llm_calls"] == 0


def test_drop_table_duplicates_removes_duplicate_only() -> None:
    """Дубль табличного разбора отбрасывается, остальные позиции сохраняются."""
    text = [
        make_position("Комплект ЗИП", "tz.docx"),
        make_position("Кабель силовой ВВГнг", "tz.docx"),
    ]
    table = [make_position("Комплект ЗИП", "tz.docx")]

    kept = drop_table_duplicates(text, table)

    assert [position.name for position in kept] == ["Кабель силовой ВВГнг"]


def test_drop_table_duplicates_ignores_other_files() -> None:
    """Позиции разных документов между собой не сравниваются."""
    text = [make_position("Комплект ЗИП", "tz.docx")]
    table = [make_position("Комплект ЗИП", "vor.xlsx")]

    assert drop_table_duplicates(text, table) == text
