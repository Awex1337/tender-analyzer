"""Проверки экрана «Тендеры» и подписей состояний."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import tender.ui
from streamlit.testing.v1 import AppTest

from tender.jobs.queue import JobStatus, State
from tender.ui.tenders import last_recalls, tender_state
from tender.workspace import TenderInfo


def make_info(
    slug: str,
    state: State | None = None,
    has_result: bool = False,
) -> TenderInfo:
    """Сведения о тендере для проверки подписей состояний."""
    status = None if state is None else JobStatus(id="1", slug=slug, state=state)
    return TenderInfo(
        slug=slug,
        title=slug,
        created_at=__import__("datetime").datetime(2024, 1, 2, 3, 4, 5),
        has_result=has_result,
        has_gold=False,
        status=status,
    )


@pytest.mark.parametrize(
    "state",
    ["queued", "running", "done", "error", "stopped"],
)
def test_tender_state_from_status(state: State) -> None:
    """Состояние задачи важнее наличия результата."""
    assert tender_state(make_info("a", state=state, has_result=True)) != ""


def test_tender_state_without_status() -> None:
    """Без задачи подпись берётся из наличия результата."""
    assert tender_state(make_info("a")) == "не обработан"
    assert tender_state(make_info("a", has_result=True)) == "готов"


def test_tender_state_matches_states_table() -> None:
    """Каждое состояние задачи имеет подпись."""
    from tender.ui.tenders import STATES

    for state in ("queued", "running", "done", "error", "stopped"):
        assert tender_state(make_info("a", state=state)) == STATES[state]


def make_tender(data_dir: Path, slug: str, title: str) -> None:
    """Создать каталог тендера с папкой ``raw`` и описанием."""
    folder = data_dir / "tenders" / slug
    (folder / "raw").mkdir(parents=True)
    (folder / "tender.json").write_text(
        json.dumps({"title": title, "created_at": "2024-01-02T03:04:05"}),
        encoding="utf-8",
    )


def run_app() -> AppTest:
    """Запустить приложение и убедиться, что оно отработало без ошибки."""
    at = AppTest.from_file(
        Path(tender.ui.__file__).with_name("app.py"), default_timeout=30
    ).run()
    assert not at.exception
    return at


def test_shows_tenders_and_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Список показывает оба тендера и подпись «не обработан»."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    make_tender(tmp_path, "a", "Тендер А")
    make_tender(tmp_path, "b", "Тендер Б")

    at = run_app()

    shown = " ".join(item.value for item in at.markdown)
    assert "Тендер А" in shown
    assert "Тендер Б" in shown
    assert "не обработан" in shown


def test_shows_ready_for_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Тендер с файлом результата помечен как готовый."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    make_tender(tmp_path, "a", "Тендер А")
    result = tmp_path / "work" / "a" / "result.json"
    result.parent.mkdir(parents=True, exist_ok=True)
    result.write_text("{}", encoding="utf-8")

    at = run_app()

    assert "готов" in " ".join(item.value for item in at.markdown)


def test_empty_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Без тендеров показывается подсказка."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))

    at = run_app()

    assert at.info[0].value == "Тендеров пока нет."


def test_last_recalls_takes_last_non_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Из журнала берётся последнее непустое значение полноты."""
    rows: list[Any] = [
        SimpleNamespace(tender="a", recall=None),
        SimpleNamespace(tender="a", recall=0.5),
        SimpleNamespace(tender="b", recall=None),
        SimpleNamespace(tender="a", recall=0.75),
    ]
    monkeypatch.setattr("tender.ui.tenders.read_bench_rows", lambda: rows)

    assert last_recalls() == {"a": 0.75}


def test_open_button_does_not_raise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Кнопка «Открыть» переключает экран без ошибки."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    make_tender(tmp_path, "a", "Тендер А")

    at = run_app()
    at.button(key="open-a").click().run()

    assert not at.exception
