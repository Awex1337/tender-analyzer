"""Сводка «что не вошло в перечень»: причины по описи."""

from __future__ import annotations

from pathlib import Path

import pytest
from record_helpers import record, save_records

from tender.ingest.inventory import DocType, DocumentRecord
from tender.problems import Problems, find_problems

_OTHER_PDF = "есть PDF с тем же именем, проверьте, тот ли это чертёж"


def _idle(path: str, doc_type: DocType = DocType.UNKNOWN, **fields: object) -> DocumentRecord:
    """Запись документа, который не участвует."""
    return record(path, doc_type, relevant=False, **fields)


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Рабочая папка тендера ``t``."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    return tmp_path / "work" / "t"


def test_unread(work: Path) -> None:
    """У каждого непрочитанного документа своя причина, порядок как в описи."""
    save_records(
        work,
        [
            _idle("1/План.dwg"),
            _idle("2/Схема.dwg"),
            record("2/Схема.pdf"),
            _idle("3/Узел.dwg"),
            record("4/Узел.pdf"),
            _idle("5/Щит.dwg"),
            _idle("5/Щит.pdf"),
            _idle("фото.jpg"),
            record("ТЗ.pdf", DocType.TECH_PART),
            _idle(
                "Письмо.doc",
                status="not_converted",
                warnings=["не сконвертирован: нет soffice"],
            ),
            _idle("Битый.pdf", warnings=["не удалось прочитать PDF: сбой"]),
            _idle(
                "а.zip",
                DocType.ARCHIVE,
                warnings=["имя сокращено: яя.txt", "не распакован: б.txt: нужен пароль"],
            ),
            _idle(
                "Книга.xlsx",
                DocType.ANSWER_BOOK,
                warnings=["в raw лежит книга расчёта — ей место рядом с raw"],
            ),
            _idle("Копия.jpg", duplicate_of="фото.jpg", duplicate_reason="same_hash"),
        ],
    )
    assert find_problems("t").unread == [
        ("1/План.dwg", "DWG не читается: приложите этот чертёж в PDF"),
        ("3/Узел.dwg", _OTHER_PDF),
        ("5/Щит.dwg", _OTHER_PDF),
        ("фото.jpg", "формат .jpg не читается"),
        ("ТЗ.pdf", "участвует, но не разбирается"),
        ("Письмо.doc", "не сконвертирован: нет soffice"),
        ("Битый.pdf", "не удалось прочитать PDF: сбой"),
        ("а.zip", "не распакован: б.txt: нужен пароль"),
        ("Книга.xlsx", "похоже на книгу сметчика, в обработку не пошла"),
    ]


def test_copies(work: Path) -> None:
    """Документ, исключённый как копия другого формата, назван вместе с копией."""
    save_records(
        work,
        [
            _idle(
                "Схема.docx",
                duplicate_of="Схема.pdf",
                duplicate_reason="same_doc_other_format",
            ),
            record("Схема.pdf"),
        ],
    )
    assert find_problems("t").copies == [("Схема.docx", "Схема.pdf")]


def test_no_inventory(work: Path) -> None:
    """Без описи и с повреждённой описью сводка пустая."""
    assert find_problems("t") == Problems()
    work.mkdir(parents=True)
    (work / "inventory.json").write_text("{", encoding="utf-8")
    assert find_problems("t") == Problems()
