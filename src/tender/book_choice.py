"""Действующий эталон хранится отдельно от первоначального сравнения."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import IO
from uuid import uuid4

from pydantic import BaseModel

from tender.book_analysis import analyze_book
from tender.books import is_book
from tender.config import gold_dir
from tender.folder_import import ACTIVE_CHANGED, FolderImport, load_folder_import
from tender.gold import load_gold
from tender.ingest.inventory import sha256_file
from tender.jobs.queue import latest_status
from tender.schema import save_positions
from tender.storage_lock import active_folder, storage_lock
from tender.workspace import save_file

_RECORD = "book-choice.json"
_STALE = "Расчёт или тендер изменился в другой вкладке. Проверьте текущий выбор."
_UNVERIFIED = "Не удалось подтвердить актуальность книги и эталона. Проверьте выбор заново."


class ManualChoice(BaseModel):
    name: str
    source: Path | None = None  # None для отдельной загрузки
    book_sha256: str
    gold_sha256: str


@dataclass(frozen=True)
class BookState:
    revision: tuple
    report: FolderImport | None = None
    current: Path | None = None
    manual: bool = False
    uploaded: bool = False
    warning: str = ""

    @property
    def ready(self) -> bool:
        return bool(self.current and not self.warning)


def _stamp(path: Path) -> tuple:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return ()
    if path.is_symlink():
        raise ValueError("Вместо файла или каталога расчётов обнаружена ссылка.")
    return path, info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns, info.st_size


def _books(folder: Path) -> list[Path]:
    return sorted(p for p in folder.iterdir() if p.suffix.lower() in {".xlsx", ".xlsm"})


def _revision(folder: Path) -> tuple:
    """Метки для повторной отрисовки. Перед записью проверяем также содержимое."""
    files = [folder / "folder-import.json", folder / _RECORD, *_books(folder)]
    if gold_dir().is_symlink():
        raise ValueError("Каталог эталонов не должен быть ссылкой.")
    files.append(gold_dir() / f"{folder.name}.json")
    root = folder / "calculations"
    if _stamp(root):
        files.append(root)
        files.extend(sorted(root.rglob("*")))
    return (_stamp(folder), *map(_stamp, files))


def _verified(path: Path, expected: str | None) -> bool:
    return path.is_file() and not path.is_symlink() and sha256_file(path) == expected


@storage_lock()
def book_state(slug: str, previous: BookState | None = None) -> BookState:
    folder = active_folder(slug)
    revision = _revision(folder)
    if previous and previous.revision == revision:
        return previous
    record = folder / _RECORD
    report = load_folder_import(slug)
    if report is None:
        if record.exists() or (folder / "calculations").exists():
            raise ValueError("Отчёт сравнения недоступен.")
        return BookState(revision)

    gold = gold_dir() / f"{slug}.json"
    books = _books(folder)
    if record.exists():
        if not record.is_file():
            raise ValueError(_UNVERIFIED)
        # Это ожидаемое различие с первоначальной рекомендацией.
        report.warnings = tuple(w for w in report.warnings if w != ACTIVE_CHANGED)
        choice = ManualChoice.model_validate_json(record.read_bytes())
        current = choice.source or Path(choice.name)
        valid = (
            current.name == choice.name and books == [folder / current.name]
            and _verified(books[0], choice.book_sha256)
            and _verified(gold, choice.gold_sha256)
            and (choice.source is None or any(
                b.path == current and b.usable and b.sha256 == choice.book_sha256
                for b in report.books
            ))
        )
        return BookState(revision, report, current, True, choice.source is None,
                         "" if valid else _UNVERIFIED)
    if report.selected and report.gold_ready and books == [folder / report.selected.name]:
        return BookState(revision, report, report.selected)
    if books or gold.exists() or report.selected:
        # В старых импортах замена могла предшествовать появлению записи выбора.
        return BookState(revision, report, Path(books[0].name) if len(books) == 1 else None,
                         warning=_UNVERIFIED)
    return BookState(revision, report)


def _check(slug: str, expected: tuple | None) -> BookState:
    state = book_state(slug)
    if expected is not None and state.revision != expected:
        raise ValueError(_STALE)
    status = latest_status(slug)
    if status and status.active:
        raise ValueError("Дождитесь окончания обработки или остановите её.")
    return state


@storage_lock()
def choose_book(slug: str, path: Path, expected: tuple) -> None:
    """Принимаем только путь из заново проверенного отчёта, под общей блокировкой."""
    state = _check(slug, expected)
    report = state.report
    if not report or path.is_absolute() or ".." in path.parts:
        raise ValueError("Недопустимый вариант расчёта.")
    book = next((b for b in report.books if b.path == path and b.usable), None)
    if not book or not book.sha256:
        raise ValueError("Эта книга не подходит для эталона.")
    if state.ready and not state.uploaded and state.current == path:
        return
    with (active_folder(slug) / "calculations" / path).open("rb") as stream:
        _replace(slug, path.name, stream, state, path, book.sha256)


@storage_lock()
def replace_book(slug: str, name: str, stream: IO[bytes], *, expected: tuple | None = None) -> None:
    """Прежняя загрузка одной книги и замена из сравнения имеют общий откат."""
    state = _check(slug, expected)
    _replace(slug, Path(name.replace("\\", "/")).name, stream, state)


def _replace(
    slug: str, base: str, stream: IO[bytes], state: BookState,
    source: Path | None = None, digest: str | None = None,
) -> None:
    if Path(base).suffix.lower() not in {".xlsx", ".xlsm"}:
        raise ValueError("Выберите книгу XLSX или XLSM.")
    folder = active_folder(slug)
    gold = gold_dir() / f"{slug}.json"
    history = folder / "old-books"
    if history.is_symlink() or base.startswith("."):
        raise ValueError("Проверьте имя книги и папку резервных копий.")
    with TemporaryDirectory(dir=folder, prefix=".book-") as tmp:
        stage = Path(tmp)
        staged = stage / base
        save_file(staged, stream)
        if digest and sha256_file(staged) != digest:
            raise ValueError(_STALE)
        if state.report and source is None and not analyze_book(staged).usable:
            raise ValueError("Книга не подходит для эталона. Проверьте структуру листа «Мат».")
        try:
            positions = load_gold(staged, slug)
        except Exception as error:
            raise ValueError("не удалось прочитать книгу. Проверьте файл и лист «Мат».") from error
        staged_gold = stage / "gold" / gold.name
        save_positions(staged_gold, positions)
        books = _books(folder)
        old = [p for p in books if p.is_file() and (state.report or is_book(p))]
        if state.report and len(books) > 1:
            raise ValueError("Найдено несколько активных книг. Проверьте содержимое тендера.")
        new = [folder / base, gold]
        if state.report:
            record = folder / _RECORD
            choice = ManualChoice(name=base, source=source, book_sha256=sha256_file(staged),
                                  gold_sha256=sha256_file(staged_gold))
            (stage / _RECORD).write_text(choice.model_dump_json(), encoding="utf-8")
            if record.exists():
                old.append(record)
            new.append(record)
        if gold.exists():
            old.append(gold)
        if any(not p.is_file() for p in old) or any(p.exists() and p not in old for p in new):
            raise ValueError("Имя файла уже занято. Проверьте книгу и эталон.")
        # Создание временной папки изменило метку самого тендера. Остальные
        # файлы, включая копии и эталон, должны остаться прежними.
        if _revision(folder)[1:] != state.revision[1:]:
            raise ValueError(_STALE)
        gold.parent.mkdir(exist_ok=True)
        backup = history / f"{datetime.now():%Y%m%d-%H%M%S}-{uuid4().hex}"
        if old:
            backup.mkdir(parents=True)
        moves = [(p, backup / p.name) for p in old if p != gold]
        if gold in old:
            (backup / "gold").mkdir()
            moves.append((gold, backup / "gold" / gold.name))
        moves.extend((staged_gold if p == gold else stage / p.name, p) for p in new)
        done = []
        try:
            for src, dst in moves:
                os.replace(src, dst)
                done.append((src, dst))
        except BaseException:
            for src, dst in reversed(done):
                os.replace(dst, src)
            raise
