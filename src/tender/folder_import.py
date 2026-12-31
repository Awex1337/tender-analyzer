"""Импорт одной внешней папки в штатное хранилище тендеров."""

from __future__ import annotations

import errno
import os
import shutil
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import BaseModel

from tender.book_analysis import BookAnalysis, BookRow
from tender.book_comparison import Change, ComparisonReport, Relation, compare_books
from tender.config import data_dir, gold_dir
from tender.control.files import ControlError, checked, separate
from tender.folder_files import CALCULATIONS, CHANGED, Snapshot, scan
from tender.gold import load_gold
from tender.ingest.inventory import sha256_file
from tender.ingest.unpack import ARCHIVE_EXTS
from tender.schema import save_positions
from tender.storage_lock import active_folder, storage_lock
from tender.workspace import require_free_slug, slugify, tenders_dir, write_tender_info

_REPORT = "folder-import.json"
ACTIVE_CHANGED = "Активная книга или эталон изменились после импорта."


class RowDifference(BaseModel):
    """Номера строк единственного листа материалов каждой сравнимой книги."""

    changes: tuple[Change, ...] = ()
    left: tuple[int, ...] = ()
    right: tuple[int, ...] = ()


class BookPair(BaseModel):
    left: Path
    right: Path
    relation: Relation
    matches: tuple[tuple[int, int], ...] = ()
    differences: tuple[RowDifference, ...] = ()


class FolderImport(BaseModel):
    """Снимок импорта. Все пути книг отсчитываются от calculations внутри тендера."""

    slug: str
    documents: int = 0
    service: tuple[str, ...] = ()
    books: tuple[BookAnalysis, ...] = ()
    copies: tuple[tuple[Path, ...], ...] = ()
    groups: tuple[tuple[Path, ...], ...] = ()
    pairs: tuple[BookPair, ...] = ()
    selected: Path | None = None
    options: tuple[Path, ...] = ()
    reasons: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    gold_sha256: str | None = None
    gold_ready: bool = False


def _report(
    slug: str, docs: int, snapshot: Snapshot, root: Path, comparison: ComparisonReport,
) -> FolderImport:
    def path(book: BookAnalysis) -> Path:
        return book.path.relative_to(root)

    def number(row: BookRow) -> int:
        n = row.position.sources[0].row
        if n is None:
            raise ValueError("У строки сравнения нет номера в расчётной книге.")
        return n

    # Позиции, листы и ячейки хранятся один раз на книгу, без копирования
    # всего их содержимого в каждую пару или группу.
    pairs = [
        BookPair(
            left=path(pair.left), right=path(pair.right), relation=pair.relation,
            matches=[(number(a), number(b)) for a, b in pair.matches],
            differences=[
                RowDifference(changes=d.changes, left=list(map(number, d.left)),
                              right=list(map(number, d.right)))
                for d in pair.differences
            ],
        )
        for pair in comparison.pairs
    ]
    reasons = comparison.reasons
    if CALCULATIONS not in snapshot.folders:
        reasons = ("Нет папки расчётов.",)
    elif not comparison.books:
        reasons = ("В папке расчётов нет файлов для сравнения.",)
    return FolderImport(
        slug=slug, documents=docs, service=snapshot.service,
        books=[replace(book, path=path(book)) for book in comparison.books],
        copies=[list(map(path, group)) for group in comparison.copies],
        groups=[list(map(path, group)) for group in comparison.groups],
        pairs=pairs, selected=path(comparison.selected) if comparison.selected else None,
        options=list(map(path, comparison.options)), reasons=reasons,
        warnings=[
            f"Содержимое архива «{path(book)}» не проверено. В нём могут быть расчёты."
            for book in comparison.books
            if book.path.suffix.lower() in ARCHIVE_EXTS | {".tar", ".gz", ".bz2", ".xz", ".tgz"}
        ],
    )


@dataclass(frozen=True)
class FolderPreview:
    source: Path
    snapshot: Snapshot
    report: FolderImport


def _analyze(
    stage: Path, slug: str, snapshot: Snapshot, hashes: dict[Path, str],
) -> FolderImport:
    root = stage / "calculations"
    if not snapshot.document_bytes:
        raise ValueError("В папке «Документы с площадки» нет непустых исходных файлов.")
    comparison = compare_books(p for p in hashes if p.is_relative_to(root))
    if any(book.sha256 != hashes[book.path] for book in comparison.books):
        raise ValueError("Не удалось подтвердить содержимое копий расчётов.")
    return _report(slug, snapshot.documents, snapshot, root, comparison)


def preview_folder(source: Path) -> FolderPreview:
    """Без публикации и без чтения содержимого документов площадки."""
    source = source.absolute()
    try:
        separate(checked(source), checked(data_dir().absolute()))
        with TemporaryDirectory() as tmp:
            stage = Path(tmp)
            (stage / "calculations").mkdir()
            snapshot, hashes = scan(source, stage, preview=True)
            report = _analyze(stage, slugify(source.name), snapshot, hashes)
            if scan(source)[0] != snapshot:
                raise ValueError(CHANGED)
            return FolderPreview(source, snapshot, report)
    except ControlError as error:
        raise ValueError(str(error)) from error


def _prepare(
    stage: Path, gold: Path, slug: str, snapshot: Snapshot, hashes: dict[Path, str],
) -> FolderImport:
    result = _analyze(stage, slug, snapshot, hashes)
    if result.selected:
        selected = stage / "calculations" / result.selected
        # Отдельная активная книга нужна для прежних операций скачивания и замены.
        active = stage / selected.name
        with selected.open("rb") as src, active.open("xb") as dst:
            shutil.copyfileobj(src, dst)
        hashes[active] = hashes[selected]
        if sha256_file(active) != hashes[selected]:
            raise ValueError("Выбранная книга изменилась после сравнения.")
        save_positions(gold, load_gold(active, slug))
        result.gold_sha256 = sha256_file(gold)
        result.gold_ready = True
    if any(sha256_file(p) != digest for p, digest in hashes.items()):
        raise ValueError("Не удалось подтвердить целостность скопированных файлов.")
    (stage / _REPORT).write_text(result.model_dump_json(), encoding="utf-8")
    return result


@storage_lock()
def _publish(
    stage: Path, gold: Path, result: FolderImport, source: Path, snapshot: Snapshot,
) -> None:
    """Каталог виден в списке только после публикации готового эталона."""
    slug = result.slug
    require_free_slug(slug)
    if scan(source)[0] != snapshot:
        raise ValueError(CHANGED)
    target = tenders_dir() / slug
    reference = gold_dir() / f"{slug}.json"
    try:
        if result.gold_ready:
            reference.parent.mkdir(exist_ok=True)
            # Два имени только у готового JSON, до уборки временной папки.
            # Если имя занято даже вне общей блокировки, link откажет без замены.
            os.link(gold, reference)
        stage.rename(target)
    except BaseException:
        # Не убирать чужой эталон при конфликте или наш после успешного rename.
        if stage.exists() and result.gold_ready and os.path.lexists(reference):
            # Запись на месте меняет содержимое обоих имён жёсткой ссылки.
            if (
                os.path.samestat(gold.stat(), reference.lstat())
                and sha256_file(gold) == result.gold_sha256
            ):
                reference.unlink()
        raise


def import_tender_folder(
    source: str | Path, title: str | None = None, *, preview: FolderPreview | None = None,
) -> FolderImport:
    """Создать новый тендер. При совпадении слага отказать без обновления."""
    source = Path(source).absolute()
    name = (source.name if title is None else title).strip()
    if not name:
        raise ValueError("Введите название тендера.")
    slug = slugify(name)
    try:
        separate(checked(source), checked(data_dir().absolute()))
        with storage_lock():
            require_free_slug(slug)
            tenders_dir().mkdir(exist_ok=True)
        with TemporaryDirectory(dir=tenders_dir(), prefix=".import-") as tmp:
            stage = Path(tmp).absolute() / "tender"
            gold = stage.parent / "gold.json"
            (stage / "raw").mkdir(parents=True)
            (stage / "calculations").mkdir()
            snapshot, hashes = scan(source, stage)
            if preview is not None and (
                source != preview.source or snapshot != preview.snapshot
                or any(hashes.get(stage / "calculations" / book.path) != book.sha256
                       for book in preview.report.books)
            ):
                raise ValueError(CHANGED)
            write_tender_info(stage, name)
            result = _prepare(stage, gold, slug, snapshot, hashes)
            _publish(stage, gold, result, source, snapshot)
            return result
    except ControlError as error:
        raise ValueError(str(error)) from error
    except FileExistsError as error:
        raise ValueError("Совпали пути при импорте. Проверьте имена папок и файлов.") from error
    except PermissionError as error:
        raise ValueError("Нет доступа к файлу или папке. Проверьте права чтения и записи.") from error
    except OSError as error:
        if error.errno in (errno.ENOSPC, errno.EDQUOT):
            raise ValueError("Недостаточно места для импорта тендера.") from error
        raise ValueError(f"Ошибка чтения или записи при импорте ({error.strerror}).") from error


def _copies(folder: Path) -> dict[Path, str]:
    def fail(error: OSError) -> None:
        raise error

    if folder.is_symlink() or not folder.is_dir():
        raise ValueError("Папка копий расчётов недоступна.")
    result = {}
    for parent, _, names in folder.walk(on_error=fail):
        for name in names:
            path = parent / name
            if path.is_symlink() or not path.is_file():
                raise ValueError("Недопустимый файл в копиях расчётов.")
            result[path.relative_to(folder)] = sha256_file(path)
    return result


@storage_lock()
def load_folder_import(slug: str) -> FolderImport | None:
    """Только проверенные решения. Для прежних и ручных тендеров отчёта нет."""
    folder = active_folder(slug)
    path = folder / _REPORT
    if path.is_symlink():
        raise ValueError("Отчёт импорта не должен быть ссылкой.")
    if not path.exists():
        return None
    if not path.is_file():
        raise ValueError("Отчёт импорта должен быть обычным файлом.")
    report = FolderImport.model_validate_json(path.read_bytes())
    expected = {book.path: book.sha256 for book in report.books}
    if report.slug != slug or _copies(folder / "calculations") != expected:
        raise ValueError("Копии расчётов изменились. Нужно повторное сравнение.")
    if report.selected:
        if report.selected not in expected:
            raise ValueError("В отчёте нет выбранной книги.")
        active = folder / report.selected.name
        gold = gold_dir() / f"{slug}.json"
        if (
            active.is_symlink() or not active.is_file()
            or sha256_file(active) != expected[report.selected]
            or gold_dir().is_symlink() or gold.is_symlink() or not gold.is_file()
            or sha256_file(gold) != report.gold_sha256
        ):
            report.gold_ready = False
            report.warnings += (ACTIVE_CHANGED,)
    return report
