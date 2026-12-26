"""Корзина тендеров, остановка перед удалением и занятые имена."""

from __future__ import annotations

import io
import shutil
from pathlib import Path

import pytest

from tender.config import gold_dir, work_dir
from tender.jobs.queue import (
    JobStatus,
    latest_processing,
    latest_status,
    stop_and_wait,
    submit,
    write_status,
)
from tender.trash import delete_tender, empty_trash, list_trash, restore_tender
from tender.workspace import create_tender, list_tenders


@pytest.fixture
def slug(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """Тендер с документом, перечнем и эталоном."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    name = create_tender("Щит", [("а.txt", io.BytesIO(b"1"))])
    work_dir(name).mkdir(parents=True)
    (work_dir(name) / "edits.json").write_text(
        '{"base": "x", "added": [{"name": "Болт"}]}', encoding="utf-8"
    )
    gold_dir().mkdir()
    (gold_dir() / f"{name}.json").write_text("{}", encoding="utf-8")
    return name


def places(slug: str) -> list[Path]:
    """Все части тендера."""
    root = gold_dir().parent
    return [root / "tenders" / slug / "raw" / "а.txt", work_dir(slug) / "edits.json",
            gold_dir() / f"{slug}.json"]


def test_delete_and_restore_everything(slug: str) -> None:
    """В корзину уходит всё, и всё возвращается."""
    delete_tender(slug)
    assert not any(path.exists() for path in places(slug))
    assert list_tenders() == []
    item = list_trash()[0]
    assert (item.title, item.files, item.edits) == ("Щит", 1, 1)

    assert restore_tender(item.name) == slug
    assert all(path.is_file() for path in places(slug))
    assert list_trash() == []


def test_deleted_name_is_not_reused(slug: str) -> None:
    """Новый тендер с тем же названием не занимает место удалённого."""
    delete_tender(slug)
    second = create_tender("Щит", [("а.txt", io.BytesIO(b"1"))])
    assert second != slug
    assert restore_tender(list_trash()[0].name) == slug


def test_failed_delete_returns_everything(slug: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Сбой посередине не оставляет тендер разорванным."""
    real = shutil.move

    def move(source: Path, target: Path) -> object:
        if Path(target).name == "tender":
            raise OSError("диск")
        return real(source, target)

    monkeypatch.setattr("tender.trash.shutil.move", move)
    with pytest.raises(OSError, match="диск"):
        delete_tender(slug)
    assert all(path.is_file() for path in places(slug))
    assert list_trash() == []


def test_restore_refuses_occupied_place(slug: str) -> None:
    """Если место занято, корзина не трогается."""
    delete_tender(slug)
    (gold_dir().parent / "tenders" / slug / "raw").mkdir(parents=True)
    with pytest.raises(ValueError, match="уже есть"):
        restore_tender(list_trash()[0].name)
    assert len(list_trash()) == 1


def test_restore_ignores_leftover_work_folder(slug: str) -> None:
    """Рабочая папка, созданная после удаления, не мешает вернуть тендер."""
    delete_tender(slug)
    work_dir(slug).mkdir(parents=True)
    (work_dir(slug) / "new.json").write_text("{}", encoding="utf-8")
    item = list_trash()[0]
    assert restore_tender(item.name) == slug
    assert all(path.is_file() for path in places(slug))
    assert not (work_dir(slug) / "new.json").exists()
    assert (gold_dir().parent / "trash" / item.name / "leftover" / "new.json").is_file()
    assert list_trash() == []


def test_delete_stops_queued_job(slug: str) -> None:
    """Задача в очереди останавливается до удаления."""
    submit(slug)
    delete_tender(slug)
    status = latest_status(slug)
    assert status is not None and status.state == "stopped"


def test_stop_waits_for_live_worker(slug: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Пока обработчик не отпустил файлы, удаления нет; без обработчика ждать некого."""
    write_status(JobStatus(id="1", slug=slug, state="running"))
    monkeypatch.setattr("tender.jobs.queue.worker_alive", lambda: True)
    with pytest.raises(ValueError, match="не остановилась"):
        stop_and_wait(slug, timeout=0.02, poll=0.01)
    monkeypatch.setattr("tender.jobs.queue.worker_alive", lambda: False)
    stop_and_wait(slug)
    status = latest_status(slug)
    assert status is not None and status.state == "stopped"


def test_latest_processing_skips_checks(slug: str) -> None:
    """Проверка состава не считается обработкой."""
    write_status(JobStatus(id="1", slug=slug, state="done"))
    write_status(JobStatus(id="2", slug=slug, state="done", steps=["ingest"]))
    found = latest_processing(slug)
    assert found is not None and found.id == "1"


def test_empty_trash_erases_only_named(slug: str) -> None:
    """Стираются только названные тендеры корзины, действующие не тронуты."""
    late = create_tender("Поздний", [("а.txt", io.BytesIO(b"1"))])
    alive = create_tender("Живой", [("а.txt", io.BytesIO(b"1"))])
    delete_tender(slug)
    names = [item.name for item in list_trash()]
    delete_tender(late)
    empty_trash([*names, "../tenders", alive])
    assert [item.slug for item in list_trash()] == [late]
    assert [info.slug for info in list_tenders()] == [alive]


def test_empty_trash_does_not_follow_links(slug: str, tmp_path: Path) -> None:
    """Ссылка внутри тендера стирается, а файлы, на которые она ведёт, нет."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "важное.txt").write_text("1", encoding="utf-8")
    (gold_dir().parent / "tenders" / slug / "raw" / "ссылка").symlink_to(outside)
    delete_tender(slug)
    empty_trash([item.name for item in list_trash()])
    assert list_trash() == []
    assert (outside / "важное.txt").is_file()


def test_erased_name_starts_clean(slug: str) -> None:
    """Новый тендер с освободившимся именем не видит чужую обработку."""
    job = submit(slug)
    write_status(JobStatus(id=job.id, slug=slug, state="done"))
    delete_tender(slug)
    assert latest_status(slug) is not None
    empty_trash([item.name for item in list_trash()])
    assert create_tender("Щит", [("а.txt", io.BytesIO(b"1"))]) == slug
    assert latest_status(slug) is None


def test_failed_erase_stays_in_trash(slug: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Не стёрлось: тендер назван в ошибке и остаётся в списке, очистку можно повторить."""
    delete_tender(slug)
    names = [item.name for item in list_trash()]

    def fail(path: Path) -> None:
        raise PermissionError("нет прав")

    with monkeypatch.context() as patch:
        patch.setattr("tender.trash.shutil.rmtree", fail)
        with pytest.raises(ValueError, match="Щит"):
            empty_trash(names)
    assert [item.name for item in list_trash()] == names
    empty_trash(names)
    assert list_trash() == []
