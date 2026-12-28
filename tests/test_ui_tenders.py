"""Проверки экрана «Тендеры» и подписей состояний."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import tender.ui
from streamlit.testing.v1 import AppTest

from tender.jobs.queue import JobStatus, State
from tender.trash import delete_tender, list_trash
from tender.ui.tenders import tender_state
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
    assert tender_state(make_info("a")) == "Не обработан"
    assert tender_state(make_info("a", has_result=True)) == "Перечень готов"


def test_tender_state_matches_states_table() -> None:
    """Каждое состояние обработки имеет подпись."""
    from tender.ui.tenders import STATES

    for state in ("queued", "running", "done", "error", "stopped"):
        assert tender_state(make_info("a", state=state, has_result=True)) == STATES[state]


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


def shown_text(at: AppTest) -> str:
    """Весь текст экрана: обычный и со своей разметкой."""
    return " ".join(
        [item.value for item in at.markdown] + [str(item.proto.body) for item in at.get("html")]
    )


def test_shows_tenders_and_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Список показывает оба тендера и подпись «Не обработан»."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    make_tender(tmp_path, "a", "Тендер А")
    make_tender(tmp_path, "b", "Тендер Б")

    at = run_app()

    shown = shown_text(at)
    assert "Тендер А" in shown
    assert "Тендер Б" in shown
    assert "Не обработан" in shown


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

    assert "Перечень готов" in " ".join(item.value for item in at.markdown)


def test_empty_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Без тендеров показывается подсказка."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))

    at = run_app()

    assert at.info[0].value == "Тендеров пока нет."


def test_check_only_job_does_not_look_like_processing() -> None:
    """Проверка состава не выдаётся за обработку и не прячет готовый перечень."""
    from dataclasses import replace

    from tender.ui.tenders import CHECKING

    info = make_info("a", has_result=True)
    check = JobStatus(id="1", slug="a", state="running", steps=["ingest"])
    assert tender_state(replace(info, status=check)) == CHECKING
    done = check.model_copy(update={"state": "done"})
    assert tender_state(replace(info, status=done)) == "Перечень готов"
    assert tender_state(replace(info, status=done, has_result=False)) == "Не обработан"


def test_delete_and_restore(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Удаление просит подтверждения, из корзины тендер возвращается."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    make_tender(tmp_path, "a", "Тендер А")

    at = run_app()
    at.button(key="danger-delete-a").click().run()
    assert (tmp_path / "tenders" / "a").is_dir()
    at.button(key="delete-confirm").click().run()
    assert not at.exception
    assert not (tmp_path / "tenders" / "a").exists()

    at = run_app()
    assert "Тендер А" in shown_text(at)
    next(b for b in at.button if (b.key or "").startswith("restore-")).click().run()
    assert not at.exception
    assert (tmp_path / "tenders" / "a" / "raw").is_dir()


def test_empty_trash_asks_first(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Корзина очищается только после подтверждения; у пустой кнопки нет."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    make_tender(tmp_path, "a", "Тендер А")
    make_tender(tmp_path, "b", "Тендер Б")
    at = run_app()
    assert "danger-empty-trash" not in [b.key for b in at.button]
    delete_tender("a")

    at = run_app()
    at.button(key="danger-empty-trash").click().run()
    assert "Тендер А" in shown_text(at)
    at.button(key="empty-cancel").click().run()
    assert len(list_trash()) == 1

    at.button(key="danger-empty-trash").click().run()
    at.button(key="empty-confirm").click().run()
    assert not at.exception
    assert list_trash() == []
    assert (tmp_path / "tenders" / "b" / "raw").is_dir()
    assert "danger-empty-trash" not in [b.key for b in run_app().button]


def test_rename(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Новое название сохраняется, дата создания остаётся."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    make_tender(tmp_path, "a", "Тендер А")

    at = run_app()
    at.button(key="rename-a").click().run()
    at.text_input(key="rename-title").set_value("Другое имя")
    at.button(key="rename-save").click().run()
    assert not at.exception
    saved = json.loads((tmp_path / "tenders" / "a" / "tender.json").read_text(encoding="utf-8"))
    assert saved == {"title": "Другое имя", "created_at": "2024-01-02T03:04:05"}


def test_open_button_does_not_raise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Кнопка «Открыть» переключает экран без ошибки."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    make_tender(tmp_path, "a", "Тендер А")

    at = run_app()
    at.button(key="open-a").click().run()

    assert not at.exception


def test_interrupted_cleanup_no_restore(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    make_tender(tmp_path, "a", "Проба")
    delete_tender("a")
    folder = tmp_path / "trash" / list_trash()[0].name
    (folder / "info.json").rename(folder / "erasing.json")
    at = run_app()
    assert any("Очистка прервана" in warning.value for warning in at.warning)
    assert not any(button.label == "Вернуть" for button in at.button)
    at.button(key="danger-empty-trash").click().run()
    at.button(key="empty-confirm").click().run()
    assert not at.exception and not folder.exists()
