"""Сводка «что не вошло в перечень»: сбои, документы без позиций, модель."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest
from record_helpers import record, save_records

from tender.ingest.inventory import DocType
from tender.jobs.queue import read_status, submit, write_status
from tender.jobs.runner import NO_LLM_WARNING
from tender.problems import find_problems, report_warnings
from tender.schema import Position, PositionList, SourceRef, save_positions


def _report(path: Path, *warnings: str) -> None:
    """Отчёт с разделом предупреждений."""
    items = "\n".join(f"- {text}" for text in warnings) or "Нет."
    path.write_text(f"# Отчёт\n\n## Предупреждения\n\n{items}\n", encoding="utf-8")


def _position(name: str, file: str) -> Position:
    """Позиция, найденная в документе ``file``."""
    return Position(name=name, sources=[SourceRef(file=file)])


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Рабочая папка тендера ``t`` с шестью участвующими документами."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    folder = tmp_path / "work" / "t"
    save_records(
        folder,
        [
            record("Есть.pdf"),
            record("Схема.pdf"),
            record("Скан.pdf", has_text_layer=False),
            record("Сбой.pdf"),
            record("Страницы.pdf"),
            record("ВОР.xlsx", DocType.VOR),
        ],
    )
    return folder


def test_failures_are_not_shown_as_empty(work: Path) -> None:
    """Сбой и пропущенные страницы — причина, а не «позиций не дали»."""
    assert find_problems("t").empty == []

    save_positions(
        work / "positions.json",
        PositionList(
            tender="t",
            origin="pipeline",
            positions=[_position("Кабель", "Есть.pdf"), _position("Шкаф", "Страницы.pdf")],
        ),
    )
    _report(
        work / "extract_report.md",
        "Сбой.pdf: ошибка извлечения: нет таблицы",
        "Страницы.pdf: стр. 3 — скан, OCR отключён, страница пропущена",
        "Страницы.pdf: стр. 5 — скан, OCR отключён, страница пропущена",
        "ВОР.xlsx: лист «Титул»: не найдена строка заголовков ВОР",
    )

    problems = find_problems("t")
    assert problems.unread == [
        ("Сбой.pdf", "ошибка извлечения: нет таблицы"),
        ("Страницы.pdf", "не прочитаны страницы 3, 5: скан, OCR отключён"),
    ]
    assert problems.empty == [
        ("Схема.pdf", ""),
        ("Скан.pdf", "скан"),
        ("ВОР.xlsx", "не найдена строка заголовков"),
    ]
    assert problems.llm == "ok"


def test_report_without_warnings(work: Path) -> None:
    """«Нет.» и отсутствующий отчёт дают пустой список."""
    _report(work / "report.md")
    assert report_warnings(work / "report.md") == []
    assert report_warnings(work / "нет.md") == []


@pytest.mark.parametrize(
    ("report", "warning"),
    [
        ("assemble_report.md", "LLM-классификация недоступна, позиции отнесены к материалам"),
        (
            "extract_report.md",
            "Есть.pdf: стр. 1, таблица 1 — LLM недоступен, таблица разобрана правилами: сбой",
        ),
    ],
)
def test_broken_connection(work: Path, report: str, warning: str) -> None:
    """Прерванная связь с моделью видна из отчётов."""
    _report(work / report, warning)
    assert find_problems("t").llm == "broken"


@pytest.mark.parametrize(
    ("shift", "expected"),
    [(timedelta(minutes=1), "none"), (-timedelta(hours=1), "ok")],
)
def test_without_model(work: Path, shift: timedelta, expected: str) -> None:
    """Задание без модели учитывается, пока отчёт не обновили из консоли."""
    _report(work / "extract_report.md")
    (work.parents[1] / "tenders/t/raw").mkdir(parents=True)
    status = read_status(submit("t").id)
    status.state = "done"
    status.warnings = [NO_LLM_WARNING]
    status.finished_at = datetime.now() + shift
    write_status(status)
    assert find_problems("t").llm == expected
