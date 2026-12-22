"""Дубли: документы с разными номерами — разные документы."""

from __future__ import annotations

import pytest
from record_helpers import record

from tender.ingest.dedup import mark_duplicates


def _duplicates(first: str, second: str) -> int:
    """Сколько записей из пары помечено дублями."""
    records = [record(first), record(second)]
    mark_duplicates(records)
    return sum(item.duplicate_of is not None for item in records)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("Чертеж 1.docx", "Чертеж 2.pdf"),
        ("Спецификация 1.xlsx", "Спецификация 2.pdf"),
        ("Том 1/Спецификация.docx", "Том 2/Спецификация.pdf"),
        ("1. План.docx", "2. План.pdf"),
        ("Опросный лист ТТ.docx", "Опросный лист ТН.pdf"),
        ("Ведомость изм 1.xlsx", "Ведомость изм 2.pdf"),
    ],
)
def test_different_documents(first: str, second: str) -> None:
    """Похожие имена с разными номерами или словами дублями не считаются."""
    assert _duplicates(first, second) == 0


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("15Ведомость изм 2.xlsx", "Ведомость изм 2.pdf"),
        ("Ведомость изм 02.xlsx", "pdf/Ведомость_изм 2.pdf"),
        ("Приложение Ведомость.xlsx", "Ведомость.pdf"),
        ("word/Спецификация.docx", "pdf/Спецификация.pdf"),
        ("a1/Смета.xlsm", "b/Смета.xlsx"),
        ("Том 1/Схема.docx", "Схема.pdf"),
    ],
)
def test_same_document(first: str, second: str) -> None:
    """Один документ в двух форматах по-прежнему даёт один дубль."""
    assert _duplicates(first, second) == 1
