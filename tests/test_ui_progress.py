"""Тесты экрана «Ход обработки»: состояние задачи, кнопки и журнал."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from tender.jobs.queue import (
    JobStatus,
    beat,
    latest_status,
    queue_dir,
    stop_requested,
    write_status,
)
from tender.ui.progress import elapsed, log_tail
from tender.config import work_dir

# Слаг тендера, который создают тесты.
_SLUG = "test-tender"

# Текст предупреждения об отсутствующем обработчике.
_NO_WORKER = "Обработчик не запущен. Закройте программу и запустите её снова"

# Текст предупреждения о незавершённой обработке.
_INCOMPLETE = "Обработка не закончена, перечень может не соответствовать документам"


def make_tender(data_dir: Path, slug: str = _SLUG) -> str:
    """Создать каталог тендера с папкой ``raw``, чтобы его увидел список."""
    raw = data_dir / "tenders" / slug / "raw"
    raw.mkdir(parents=True)
    (raw / "doc.pdf").write_bytes(b"%PDF-1.4\n")
    return slug


def make_status(slug: str = _SLUG, **kwargs: object) -> JobStatus:
    """Состояние задачи с заданными полями и состоянием ``running`` по умолчанию."""
    fields: dict[str, object] = {"state": "running", "step": "extract"}
    fields.update(kwargs)
    return JobStatus(id=f"job-{slug}", slug=slug, **fields)  # type: ignore[arg-type]


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Каталог данных во временной папке; окружение меняется до импорта приложения."""
    path = tmp_path / "data"
    monkeypatch.setenv("TENDER_DATA_DIR", str(path))
    return path


def open_progress(data_dir: Path, slug: str = _SLUG) -> AppTest:
    """Запустить приложение и открыть экран «Ход обработки» выбранного тендера."""
    at = AppTest.from_file(
        Path(__import__("tender.ui", fromlist=["__file__"]).__file__).with_name("app.py"),
        default_timeout=30,
    ).run()
    assert not at.exception
    at.radio(key="screen").set_value("Ход обработки").run()
    assert not at.exception
    at.selectbox(key="slug").set_value(slug).run()
    assert not at.exception
    return at


def texts(at: AppTest) -> list[str]:
    """Все текстовые элементы кадра: заголовки, подзаголовки, markdown и подписи."""
    return [
        el.value
        for el in [
            *at.header,
            *at.subheader,
            *at.markdown,
            *at.caption,
            *at.error,
        ]
    ]


def values(elements: object) -> list[str]:
    """Значения ``.value`` из списка элементов Streamlit."""
    return [el.value for el in elements]  # type: ignore[union-attr]


def test_no_job_shows_hint_and_start_creates_queued(data_dir: Path) -> None:
    """Без задачи показывается подсказка, кнопка «Обработать» ставит задачу в очередь."""
    slug = make_tender(data_dir)
    at = open_progress(data_dir, slug)

    assert "Тендер ещё не обрабатывался." in values(at.info)
    assert latest_status(slug) is None

    at.button(key="job-start").click().run()
    assert not at.exception

    status = latest_status(slug)
    assert status is not None
    assert status.state == "queued"
    assert (queue_dir() / f"{status.id}.status.json").is_file()


def test_running_status_shows_progress_and_stop_button(data_dir: Path) -> None:
    """Задача в работе: показан прогресс по документам, кнопка останавливает задачу."""
    slug = make_tender(data_dir)
    status = make_status(slug, doc_no=2, doc_total=5, doc="Документ 2")
    write_status(status)

    at = open_progress(data_dir, slug)
    assert not at.exception
    # У ``st.progress`` подпись лежит в ``text``, а ``value`` — это доля прогресса.
    assert at.progress[0].text == "Документ 2 из 5: Документ 2"
    assert at.progress[0].value == pytest.approx(0.4)

    at.button(key="job-stop").click().run()
    assert not at.exception
    assert stop_requested(status.id)


def test_error_status_shows_error_and_warning(data_dir: Path) -> None:
    """Ошибка задачи показана вместе с предупреждением о неполноте перечня."""
    slug = make_tender(data_dir)
    write_status(make_status(slug, state="error", error="сбой"))

    at = open_progress(data_dir, slug)
    assert not at.exception
    assert "сбой" in "\n".join(texts(at))
    assert _INCOMPLETE in values(at.warning)


def test_worker_warning_appears_without_beat(data_dir: Path) -> None:
    """Без отметки воркера показывается предупреждение, после ``beat()`` — нет."""
    slug = make_tender(data_dir)
    write_status(make_status(slug))

    at = open_progress(data_dir, slug)
    assert _NO_WORKER in values(at.warning)

    beat()
    at = open_progress(data_dir, slug)
    assert not at.exception
    assert _NO_WORKER not in values(at.warning)


def test_elapsed_without_start() -> None:
    """Без ``started_at`` продолжительность неизвестна."""
    assert elapsed(make_status(state="queued", started_at=None)) == "—"


def test_elapsed_formats_minutes_and_seconds() -> None:
    """Продолжительность форматируется как «N мин NN с», в том числе меньше минуты."""
    started = datetime(2024, 1, 1, 12, 0, 0)
    status = make_status(started_at=started)

    assert elapsed(status, started + timedelta(seconds=65)) == "1 мин 05 с"
    assert elapsed(status, started + timedelta(seconds=9)) == "0 мин 09 с"


def test_elapsed_prefers_finished_at() -> None:
    """Если задача закончена, берётся ``finished_at``, а не текущий момент."""
    started = datetime(2024, 1, 1, 12, 0, 0)
    finished = started + timedelta(seconds=125)
    status = make_status(started_at=started, finished_at=finished)

    assert elapsed(status, finished + timedelta(hours=1)) == "2 мин 05 с"


def test_log_tail_returns_last_lines(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Из журнала отдаются последние 30 строк; без файла — пустая строка."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    logs = work_dir(_SLUG) / "logs"
    logs.mkdir(parents=True)
    lines = [f"строка {number}" for number in range(1, 41)]
    (logs / "job.log").write_text("\n".join(lines), encoding="utf-8")

    assert log_tail(_SLUG) == "\n".join(lines[-30:])
    assert log_tail("нет-такого-тендера") == ""
