"""Корзина тендеров, остановка перед удалением и занятые имена."""

from __future__ import annotations

import fcntl
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest
import tender.trash as trash

from tender.config import gold_dir, work_dir
from tender.jobs import queue, worker
from tender.jobs.queue import (
    JobStatus,
    latest_processing,
    latest_status,
    stop_and_wait,
    submit,
    write_status,
)
from tender.tender_files import add_documents
from tender.trash import delete_tender, empty_trash, list_trash, restore_tender
from tender.workspace import create_tender, list_tenders, rename_tender, require_tender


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
    real = Path.rename

    def move(source: Path, target: Path) -> object:
        if Path(target).name == "tender":
            raise OSError("диск")
        return real(source, target)

    monkeypatch.setattr("tender.trash.Path.rename", move)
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


def trashed(slug: str) -> Path:
    delete_tender(slug)
    return trash.trash_dir() / list_trash()[0].name


def contents(slug: str) -> list[bytes]:
    return [path.read_bytes() for path in places(slug)]


def test_book_result_and_edits(slug: str) -> None:
    book = places(slug)[0].parents[1] / "book.xlsx"
    result = work_dir(slug) / "result.json"
    book.write_bytes(b"book")
    result.write_bytes(b"result")
    original = contents(slug)
    restore_tender(trashed(slug).name)
    assert contents(slug) == original
    assert (book.read_bytes(), result.read_bytes()) == (b"book", b"result")


def test_unprocessed_and_occupied_gold(slug: str) -> None:
    new = create_tender("Проба", [("x", io.BytesIO(b"new"))])
    folder = trashed(new)
    gold = gold_dir() / f"{new}.json"
    gold.write_bytes(b"other")
    with pytest.raises(ValueError, match="уже есть"):
        restore_tender(folder.name)
    assert gold.read_bytes() == b"other"
    gold.unlink()
    restore_tender(folder.name)
    assert (trash.tenders_dir() / new / "raw/x").read_bytes() == b"new"
    assert not work_dir(new).exists() and not gold.exists()


@pytest.mark.parametrize("missing", ["work", "gold.json", "tender", "tender/raw/а.txt", "work/edits.json"])
def test_incomplete_set(slug: str, missing: str) -> None:
    folder = trashed(slug)
    (folder / missing).rename(folder.parent.parent / "saved")
    with pytest.raises(ValueError):
        restore_tender(folder.name)
    assert not any(path.exists() for path in places(slug))
    assert (folder / "info.json").is_file()


@pytest.mark.parametrize("restoring", [False, True])
def test_failed_rollback(slug: str, monkeypatch: pytest.MonkeyPatch, restoring: bool) -> None:
    original = contents(slug)
    if restoring:
        folder = trashed(slug)
    real = trash._move

    def fail(source: Path, target: Path) -> None:
        if target.name in ("tender", slug) and target.parent != work_dir(slug).parent:
            raise OSError("диск")
        if source.name in ("gold.json", f"{slug}.json") and (
            (target.name == "gold.json") == restoring
        ):
            raise OSError("откат")
        real(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(trash, "_move", fail)
        with pytest.raises(ValueError, match="ручного"):
            if restoring:
                restore_tender(folder.name)
            else:
                delete_tender(slug)
    folder = next(trash.trash_dir().iterdir())
    assert (folder / "moving.json").is_file()
    with pytest.raises(ValueError):
        restore_tender(folder.name)
    empty_trash([folder.name])
    saved = [folder / "tender/raw/а.txt", folder / "work/edits.json", folder / "gold.json"]
    for live, kept, expected in zip(places(slug), saved, original, strict=True):
        assert live.exists() != kept.exists()
        assert (live if live.exists() else kept).read_bytes() == expected


def test_interrupted_erase(slug: str, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = trashed(slug)
    real = shutil.rmtree

    def partial(path: Path) -> None:
        real(path)
        raise OSError("диск")

    with monkeypatch.context() as patch:
        patch.setattr(shutil, "rmtree", partial)
        with pytest.raises(ValueError, match="Повторите"):
            empty_trash([folder.name])
    with pytest.raises(ValueError, match="очистка"):
        restore_tender(folder.name)
    assert not any(path.exists() for path in places(slug))
    empty_trash([folder.name])
    assert not folder.exists()


@pytest.mark.parametrize("first,second", [("restore", "restore"), ("restore", "erase"), ("erase", "restore")])
def test_competing_operations(
    slug: str, monkeypatch: pytest.MonkeyPatch, first: str, second: str
) -> None:
    original = contents(slug)
    folder = trashed(slug)
    entered, competing, release = Event(), Event(), Event()
    real = trash._move

    def pause(source: Path, target: Path) -> None:
        real(source, target)
        if not entered.is_set():
            entered.set()
            assert release.wait(5)

    def run(action: str) -> None:
        if action == "erase":
            empty_trash([folder.name])
        else:
            restore_tender(folder.name)

    def compete() -> None:
        competing.set()
        run(second)

    monkeypatch.setattr(trash, "_move", pause)
    with ThreadPoolExecutor(2) as pool:
        one = pool.submit(run, first)
        try:
            assert entered.wait(5)
            two = pool.submit(compete)
            assert competing.wait(5)
            assert not two.done()
        finally:
            release.set()
        one.result()
        if second == "restore":
            with pytest.raises(ValueError):
                two.result()
        else:
            two.result()
    assert not folder.exists()
    if first == "restore":
        assert contents(slug) == original
    else:
        assert not any(path.exists() for path in places(slug))


@pytest.mark.parametrize("level", ["tender", "item", "info", "nested", "work", "root"])
def test_link_boundaries(slug: str, tmp_path: Path, level: str) -> None:
    outside = tmp_path / "outside"
    if level == "tender":
        path = trash.tenders_dir() / slug
        path.rename(outside)
        path.symlink_to(outside)
        with pytest.raises(ValueError):
            delete_tender(slug)
        assert (outside / "raw/а.txt").read_bytes() == b"1"
        return
    folder = trashed(slug)
    path = {"item": folder, "info": folder / "info.json", "nested": folder / "tender/raw/а.txt",
            "work": folder / "work", "root": folder.parent}[level]
    path.rename(outside)
    path.symlink_to(outside)
    check = outside if outside.is_file() else next(p for p in outside.rglob("*") if p.is_file())
    expected = check.read_bytes()
    with pytest.raises(ValueError):
        restore_tender(folder.name)
    if level == "root":
        with pytest.raises(ValueError):
            empty_trash([folder.name])
    else:
        empty_trash([folder.name])
    assert check.read_bytes() == expected


@pytest.mark.parametrize("bad", ["../other", "/outside", "other", "..", None, ""])
def test_invalid_info(slug: str, bad: str | None) -> None:
    folder = trashed(slug)
    path = folder / "info.json"
    data = json.loads(path.read_text())
    data["slug"] = bad
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        restore_tender(folder.name)
    empty_trash([folder.name])
    assert (folder / "tender/raw/а.txt").read_bytes() == b"1"


@pytest.mark.parametrize("lost", [False, True])
def test_old_format(slug: str, lost: bool) -> None:
    original = contents(slug)
    folder = trashed(slug)
    path = folder / "info.json"
    data = json.loads(path.read_text())
    del data["inventory"]
    path.write_text(json.dumps(data))
    if lost:
        (folder / "work/edits.json").unlink()
        with pytest.raises(ValueError):
            restore_tender(folder.name)
    else:
        restore_tender(folder.name)
        assert contents(slug) == original


def test_cannot_queue_deleted(slug: str) -> None:
    folder = trashed(slug)
    with pytest.raises(ValueError, match="удалён"):
        submit(slug)
    assert (folder / "tender/raw/а.txt").read_bytes() == b"1"


def test_restore_rollback_with_leftover(slug: str, monkeypatch: pytest.MonkeyPatch) -> None:
    original = contents(slug)
    folder = trashed(slug)
    work_dir(slug).mkdir()
    leftover = work_dir(slug) / "later"
    leftover.write_bytes(b"later")
    real = trash._move

    def fail(source: Path, target: Path) -> None:
        if source.name == "tender":
            raise OSError("диск")
        real(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(trash, "_move", fail)
        with pytest.raises(OSError, match="диск"):
            restore_tender(folder.name)
    assert leftover.read_bytes() == b"later"
    restore_tender(folder.name)
    assert (folder / "leftover/later").read_bytes() == b"later"
    assert contents(slug) == original


@pytest.mark.parametrize("broken", ["{", "{}", "[]"])
def test_unreadable_info_is_protected(slug: str, broken: str) -> None:
    folder = trashed(slug)
    (folder / "info.json").write_text(broken)
    issues: list[str] = []
    assert not list_trash(issues)
    assert issues and folder.name in issues[0]
    empty_trash([folder.name])
    assert (folder / "tender/raw/а.txt").read_bytes() == b"1"


def test_queue_cleanup_retry(slug: str, monkeypatch: pytest.MonkeyPatch) -> None:
    submit(slug)
    folder = trashed(slug)

    def fail(name: str) -> None:
        raise OSError("диск")

    with monkeypatch.context() as patch:
        patch.setattr(trash, "forget_jobs", fail)
        with pytest.raises(ValueError, match="диск"):
            empty_trash([folder.name])
    assert list_trash()[0].erasing
    empty_trash([folder.name])
    assert latest_status(slug) is None


@pytest.mark.parametrize("restoring", [False, True])
def test_interrupt_after_work_rename(slug: str, restoring: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    """SIGINT после системного вызова, до возврата из rename. У старой записи нет описи."""
    work = work_dir(slug)
    (work / "edits.json").unlink()
    (work / ".a8/history").mkdir(parents=True)
    (work / ".a8/history/result.json").write_bytes(b"before")
    (work / "result.json").write_bytes(b"after")
    if restoring:
        folder = trashed(slug)
        info = folder / "info.json"
        old = json.loads(info.read_text())
        del old["inventory"]
        info.write_text(json.dumps(old))

    rename = Path.rename

    def interrupt(source: Path, target: Path) -> None:
        rename(source, target)
        if (target if restoring else source) == work:
            signal.raise_signal(signal.SIGINT)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", interrupt)
        with pytest.raises(KeyboardInterrupt):
            if restoring:
                restore_tender(folder.name)
            else:
                delete_tender(slug)
    if restoring:
        assert json.loads(info.read_text()) == old
        assert (folder / "work/result.json").read_bytes() == b"after"
        restore_tender(folder.name)
        assert not folder.exists()
    else:
        assert not list(trash.trash_dir().iterdir())
    assert (work / "result.json").read_bytes() == b"after"
    assert (work / ".a8/history/result.json").read_bytes() == b"before"
    assert places(slug)[0].read_bytes() == b"1"


def test_interrupt_at_commit(slug: str, monkeypatch: pytest.MonkeyPatch) -> None:
    original = contents(slug)
    rename, unlink = Path.rename, Path.unlink

    def publish(source: Path, target: Path) -> None:
        rename(source, target)
        if target.name == "info.json":
            raise KeyboardInterrupt

    def finish(path: Path) -> None:
        unlink(path)
        if path.name == "moving.json":
            raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", publish)
        with pytest.raises(KeyboardInterrupt):
            delete_tender(slug)
    item = list_trash()[0]
    assert not any(path.exists() for path in places(slug))
    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", finish)
        with pytest.raises(KeyboardInterrupt):
            restore_tender(item.name)
    assert contents(slug) == original
    assert not list_trash()


def test_stale_beat_during_launch(slug: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Остановку между выбором и запуском подтверждает сам обработчик."""
    job = submit(slug)
    queue._write_json(queue.queue_dir() / queue.BEAT_NAME,
                      {"pid": os.getpid(), "time": time.time() - 15.5})
    ready, release = Event(), Event()
    started = tmp_path / "started"

    def command(job_id: str) -> list[str]:
        ready.set()
        assert release.wait(5)
        return [sys.executable, "-c", f"open({str(started)!r}, 'w').close()"]

    stop = queue.request_stop

    def notify(job_id: str) -> None:
        stop(job_id)
        assert queue.read_status(job_id).state == "running"
        release.set()

    monkeypatch.setattr(queue, "request_stop", notify)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(worker.run_next, command, 0.01)
        try:
            assert ready.wait(5)
            assert not queue.worker_alive()
            worker.recover()
            assert queue.read_status(job.id).state == "running"
            folder = trashed(slug)
        finally:
            release.set()
        assert future.result(5) == job.id
    assert not started.exists() and not work_dir(slug).exists()
    assert queue.read_status(job.id).state == "stopped"
    assert (folder / "tender/raw/а.txt").read_bytes() == b"1"
    assert (folder / "work/logs/job.log").read_bytes() == b""


def test_child_keeps_lock_after_parent_closes(slug: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Даже конечный статус не разрешает перемещение, пока жив дочерний процесс."""
    original = contents(slug)
    job = submit(slug)
    write_status(JobStatus(id=job.id, slug=slug, state="done"))
    with queue.processing_lock(slug) as fd:
        assert fd is not None
        process = subprocess.Popen(
            [sys.executable, "-c", "import sys; sys.stdin.read()"],
            stdin=subprocess.PIPE, pass_fds=(fd,),
        )
    try:
        monkeypatch.setattr(trash, "stop_and_wait", lambda s: stop_and_wait(s, timeout=0))
        with pytest.raises(ValueError, match="не остановилась"):
            delete_tender(slug)
        assert contents(slug) == original and not list_trash()
    finally:
        process.communicate(timeout=5)
    assert restore_tender(trashed(slug).name) == slug
    assert contents(slug) == original


def test_stale_submit_after_cleanup(slug: str) -> None:
    require_tender(slug)
    empty_trash([trashed(slug).name])
    with pytest.raises(ValueError, match="удалён"):
        submit(slug)
    assert worker.run_next() is None
    assert not list(queue.queue_dir().glob("*"))
    assert not work_dir(slug).exists()
    assert create_tender("Щит", [("новый", io.BytesIO(b"new"))]) == slug
    assert (trash.tenders_dir() / slug / "raw/новый").read_bytes() == b"new"


@pytest.mark.parametrize("running", [False, True])
def test_queue_links_during_stop(slug: str, tmp_path: Path, running: bool) -> None:
    job = submit(slug)
    outside = tmp_path / "control"
    outside.write_bytes(b"protected")
    stamp = outside.stat().st_mtime_ns
    status = queue.queue_dir() / f"{job.id}.status.json"
    status.with_suffix(".json.tmp").symlink_to(outside)
    if running:
        write_status(JobStatus(id=job.id, slug=slug, state="running"))
        flag = queue.queue_dir() / f"{job.id}.stop"
        flag.symlink_to(outside)
        queue.request_stop(job.id)
        assert not flag.is_symlink() and flag.read_bytes() == b""
    delete_tender(slug)
    assert outside.read_bytes() == b"protected" and outside.stat().st_mtime_ns == stamp
    assert not status.is_symlink() and queue.read_status(job.id).state == "stopped"
    assert list_trash()[0].slug == slug


@pytest.mark.parametrize("rename", [True, False])
def test_change_after_inventory(slug: str, monkeypatch: pytest.MonkeyPatch, rename: bool) -> None:
    """Вторая вкладка дошла именно до захвата блокировки после подготовки описи."""
    inventory_ready, waiting = Event(), Event()
    move_all, flock = trash._move_all, fcntl.flock
    original = contents(slug)

    def pause(*args, **kwargs) -> None:
        inventory_ready.set()
        assert waiting.wait(5)
        move_all(*args, **kwargs)

    def observe(fd: int, operation: int) -> None:
        if inventory_ready.is_set() and operation == fcntl.LOCK_EX:
            waiting.set()
        flock(fd, operation)

    monkeypatch.setattr(trash, "_move_all", pause)
    monkeypatch.setattr(fcntl, "flock", observe)
    with ThreadPoolExecutor(2) as pool:
        deletion = pool.submit(trashed, slug)
        assert inventory_ready.wait(5)
        if rename:
            change = pool.submit(rename_tender, slug, "Другое название")
        else:
            change = pool.submit(add_documents, slug, [("ещё", io.BytesIO(b"two"))])
        folder = deletion.result(6)
        with pytest.raises(ValueError):
            change.result(5)
    info = json.loads((folder / "info.json").read_text())
    assert info["title"] == "Щит" and info["files"] == 1
    assert restore_tender(folder.name) == slug
    assert contents(slug) == original
    assert list_tenders()[0].title == "Щит"
    assert not (trash.tenders_dir() / slug / "raw/ещё").exists()
