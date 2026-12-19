"""Тесты :mod:`tender.ingest.classify`: по одному на каждое правило."""

from __future__ import annotations

import pytest

from tender.ingest.classify import RELEVANT_TYPES, classify, is_relevant
from tender.ingest.inventory import DocType

# (имя без расширения, расширение, ожидаемый тип, head, answer_book)
_CASES: list[tuple[str, str, DocType, str, bool]] = [
    ("архив", ".zip", DocType.ARCHIVE, "", False),
    ("Расчет", ".xlsx", DocType.ANSWER_BOOK, "", True),
    ("Приложение_ВОР изм 2", ".xlsx", DocType.VOR, "", False),
    ("15ВОР изм 2", ".pdf", DocType.VOR, "", False),
    ("док", ".docx", DocType.VOR, "Ведомость объёмов работ по объекту", False),
    ("12ол1", ".pdf", DocType.QUESTIONNAIRE, "", False),
    ("13ол2", ".pdf", DocType.QUESTIONNAIRE, "", False),
    ("док", ".pdf", DocType.QUESTIONNAIRE, "Опросный лист на насос", False),
    ("14Программа_ПНР котельной", ".pdf", DocType.PNR_PROGRAM, "", False),
    ("ТЧЗД", ".docx", DocType.TECH_PART, "", False),
    ("Текстовая часть ТЧКД_И2 ИЗМ", ".docx", DocType.TECH_PART, "", False),
    ("П3300024-М7-2024-1-КД", ".docx", DocType.TECH_PART, "", False),
    ("РНМЦ", ".xlsx", DocType.ESTIMATE, "", False),
    ("822_ИД-СМ", ".pdf", DocType.ESTIMATE, "Локальный сметный расчет", False),
    ("Извещение", ".docx", DocType.PROCUREMENT, "", False),
    ("ч. IV Проект Договора", ".docx", DocType.PROCUREMENT, "", False),
    ("Формы", ".docx", DocType.PROCUREMENT, "", False),
    ("Информация", ".docx", DocType.UNKNOWN, "", False),
    ("2.1_паспорт насоса", ".pdf", DocType.REFERENCE, "", False),
    ("8_фотоотчет", ".pdf", DocType.REFERENCE, "", False),
    ("Заключение №398", ".pdf", DocType.REFERENCE, "", False),
    ("822-ИД-ПЗ т1 ", ".pdf", DocType.PROJECT_SECTION, "", False),
    ("822-ИД-ПОС т5", ".pdf", DocType.PROJECT_SECTION, "", False),
    ("822-ИД-ИОС1 т3", ".pdf", DocType.PROJECT_SECTION, "", False),
    ("1", ".pdf", DocType.SPEC_DRAWING, "", False),
    ("01. Схема ИТС", ".pdf", DocType.SPEC_DRAWING, "", False),
    ("док", ".pdf", DocType.SPEC_DRAWING, "Спецификация оборудования", False),
    ("прочее", ".txt", DocType.UNKNOWN, "", False),
]


@pytest.mark.parametrize(
    ("stem", "ext", "expected", "head", "answer_book"),
    _CASES,
    ids=[f"{stem}|{ext}" for stem, ext, *_ in _CASES],
)
def test_classify(
    stem: str, ext: str, expected: DocType, head: str, answer_book: bool
) -> None:
    doc_type, reason = classify(stem, ext, head=head, answer_book=answer_book)
    assert doc_type is expected
    assert reason.strip()


@pytest.mark.parametrize(
    ("doc_type", "expected"),
    [
        (DocType.VOR, True),
        (DocType.TECH_PART, True),
        (DocType.SPEC_DRAWING, True),
        (DocType.QUESTIONNAIRE, True),
        (DocType.ESTIMATE, False),
        (DocType.UNKNOWN, False),
    ],
)
def test_is_relevant(doc_type: DocType, expected: bool) -> None:
    assert is_relevant(doc_type) is expected


def test_relevant_types_cover_relevant_documents() -> None:
    assert RELEVANT_TYPES == {
        DocType.VOR,
        DocType.TECH_PART,
        DocType.SPEC_DRAWING,
        DocType.QUESTIONNAIRE,
    }
