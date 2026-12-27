"""Распаковка архивов пакета тендера в рабочую папку ``files/``.

Модуль работает на стандартной библиотеке: ``zipfile`` для ZIP-архивов и
внешние утилиты ``unrar``/``unar``/``7z`` (через :mod:`subprocess`) для RAR и 7Z. Имена
файлов внутри ZIP починяются (UTF-8, cp866, ``#UXXXX``) и сокращаются до предела
Linux, небезопасные пути и служебные файлы отбрасываются, суммарный объём
распаковки ограничен. Повреждённый или зашифрованный файл не мешает остальным.
"""

from __future__ import annotations

import re
import shutil
import time
import zipfile
import zlib
from collections.abc import Iterator
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from tender.ingest.archive_stream import (
    AttemptError, Entry, ListingError, Refusal, commands, entries, output,
)
from tender.ingest.names import decode_zip_name, is_service_path, shorten_name

__all__ = [
    "ARCHIVE_EXTS",
    "EXTERNAL_SUCCESS",
    "TARGET_CONFLICT",
    "UnpackError",
    "fix_zip_name",
    "is_office_temp",
    "is_unsafe_path",
    "remove_office_temp",
    "unpack_all",
]

# Расширения архивов, которые распаковываются.
ARCHIVE_EXTS = {".zip", ".rar", ".7z"}

# Имя папки, куда кладётся содержимое архива ``<stem>``.
UNPACKED_SUFFIX = "__unpacked"

# Таймаут внешней утилиты распаковки, секунд.
_EXTERNAL_TIMEOUT = 600

EXTERNAL_SUCCESS = "Архив распакован программой "
TARGET_CONFLICT = "архив не распакован: ссылка или совпадение путей распаковки"

# Отметки записи ZIP: имя в UTF-8 и шифрование паролем.
_UTF8_FLAG = 0x800
_ENCRYPTED_FLAG = 0x1

# Ошибки одного файла архива: они не мешают распаковать остальные.
_DAMAGED_ERRORS = (zipfile.BadZipFile, zlib.error, EOFError)
_ENTRY_ERRORS = (*_DAMAGED_ERRORS, RuntimeError, NotImplementedError, OSError)

# Служебные файлы Office: временные файлы и файлы блокировок LibreOffice.
_OFFICE_TEMP_PREFIXES = ("~$", ".~lock")

# Запасной способ записи имени: cp866-имена в ZIP без UTF-8-флага.
_FALLBACK_CODECS = ("cp866",)

# Имена вида ``#U0420`` (кириллица, записанная побайтово).
_UNICODE_ESCAPE_RE = re.compile(r"#U([0-9A-Fa-f]{4})")

# Максимальный суммарный объём распаковки: 5 ГиБ.
_MAX_TOTAL_BYTES = 5 * 1024**3

# Максимальная глубина вложенности архивов.
_MAX_DEPTH = 3

# Готовое сообщение о превышении лимита объёма.
_SIZE_LIMIT_MESSAGE = (
    "Превышен лимит объёма распаковки 5 ГБ: архив не распакован."
)


class UnpackError(Exception):
    """Распаковка невозможна: превышен лимит объёма или ошибка архива."""


def is_office_temp(name: str) -> bool:
    """True, когда ``name`` — временный файл Office или файл блокировки LibreOffice."""
    base = Path(name).name
    return base.startswith(_OFFICE_TEMP_PREFIXES)


def remove_office_temp(root: Path) -> list[Path]:
    """Рекурсивно удалить временные файлы Office под ``root``; вернуть удалённые."""
    base = Path(root)
    if not base.is_dir():
        return []

    removed: list[Path] = []
    for candidate in sorted(base.rglob("*")):
        if candidate.is_file() and is_office_temp(candidate.name):
            candidate.unlink()
            removed.append(candidate)
    return removed


def fix_zip_name(name: str, flag_bits: int) -> str:
    """Починить имя файла из ZIP: кодировку, escape-последовательности и слэши."""
    # Флаг 0x800 означает «имя уже в UTF-8»; без него Python трактует имя как cp437.
    if not flag_bits & 0x800:
        for codec in _FALLBACK_CODECS:
            try:
                name = name.encode("cp437").decode(codec)
            except (UnicodeEncodeError, UnicodeDecodeError):
                continue

    name = _UNICODE_ESCAPE_RE.sub(lambda match: chr(int(match.group(1), 16)), name)
    return name.replace("\\", "/")


def is_unsafe_path(name: str) -> bool:
    """True, когда ``name`` выходит за пределы папки распаковки (абсолютный путь, диск, ``..``)."""
    if name.startswith("/"):
        return True
    if len(name) > 1 and name[1] == ":":
        return True
    return ".." in name.split("/")


def _target_dir(archive: Path) -> Path:
    """Папка распаковки архива: ``<родитель>/<stem>__unpacked``."""
    return archive.parent / f"{archive.stem}{UNPACKED_SUFFIX}"


def _archives(files_dir: Path, processed: set[Path]) -> list[Path]:
    """Архивы под ``files_dir`` (без ``processed``), отсортированные по пути."""
    found = [
        candidate
        for candidate in files_dir.rglob("*")
        if candidate.is_file()
        and candidate.suffix.lower() in ARCHIVE_EXTS
        and candidate not in processed
    ]
    return sorted(found)


def _add_bytes(total: int, size: int, max_total_bytes: int) -> int:
    """Прибавить ``size`` к ``total``, проверив лимит :data:`UnpackError`."""
    if total + size > max_total_bytes:
        raise UnpackError(_SIZE_LIMIT_MESSAGE)
    return total + size


def _entry_name(info: zipfile.ZipInfo) -> str:
    """Имя записи ZIP с верной кодировкой и прямыми слэшами."""
    utf8 = bool(info.flag_bits & _UTF8_FLAG)
    # Без отметки UTF-8 zipfile читает имя как cp437: обратная запись даёт исходные байты.
    raw = info.orig_filename.encode("utf-8" if utf8 else "cp437")
    return fix_zip_name(decode_zip_name(raw, utf8, info.extra), _UTF8_FLAG)


def _entry_error(info: zipfile.ZipInfo, error: Exception) -> str:
    """Понятная причина, по которой файл архива не распакован."""
    if info.flag_bits & _ENCRYPTED_FLAG:
        return "нужен пароль"
    if isinstance(error, _DAMAGED_ERRORS):
        return "файл повреждён"
    return str(error)


def _unpack_zip(
    archive: Path, target: Path, total: int, max_total_bytes: int
) -> tuple[int, list[str]]:
    """Распаковать ZIP-архив; вернуть новый суммарный объём и предупреждения."""
    warnings: list[str] = []
    try:
        stream = zipfile.ZipFile(archive)
    except zipfile.BadZipFile:
        return total, ["архив повреждён"]

    with stream:
        for info in stream.infolist():
            name = _entry_name(info)
            # Проверка стоит до создания папок: запись «../../x/» создала бы их снаружи.
            if is_unsafe_path(name):
                warnings.append(f"пропущен небезопасный путь: {name}")
                continue
            if is_office_temp(name) or is_service_path(name):
                continue

            short = "/".join(shorten_name(part) for part in name.split("/"))
            if short != name:
                warnings.append(f"имя сокращено: {name}")
            member = target / short
            is_folder = name.endswith("/")
            if not is_folder:
                total = _add_bytes(total, info.file_size, max_total_bytes)

            try:
                if is_folder:
                    member.mkdir(parents=True, exist_ok=True)
                    continue
                member.parent.mkdir(parents=True, exist_ok=True)
                with stream.open(info) as source, member.open("wb") as sink:
                    shutil.copyfileobj(source, sink)
            except _ENTRY_ERRORS as error:
                warnings.append(f"не распакован: {name}: {_entry_error(info, error)}")
                if member.is_file():
                    member.unlink()

    return total, warnings


def _paths(items: list[Entry], root: Path, wrapper: str | None) -> list[Path]:
    """Проверить весь список до чтения данных. Никакие ссылки не восстанавливаем."""
    seen: set[Path] = set()
    paths = []
    for item in items:
        name = item.name.replace("\\", "/")
        path = Path(name)
        if (is_unsafe_path(name) or not path.parts or "\x00" in name
                or "\n" in name or "\r" in name or path in seen):
            raise Refusal("небезопасный путь или совпадение имён")
        seen.add(path)
        paths.append(path)
    # unar по умолчанию добавляет папку с именем архива при нескольких корнях.
    if wrapper and len({path.parts[0] for path in paths}) > 1:
        if wrapper in (".", ".."):
            raise Refusal("небезопасное имя папки архива")
        root /= wrapper
    return [root / path for path in paths]


def _write_stream(items: list[Entry], paths: list[Path], chunks: Iterator[bytes],
                  remaining: int) -> None:
    """Утилита печатает файлы подряд. Отделяем по длине, сверяем доступные CRC."""
    buf = memoryview(b"")
    for entry, path in zip(items, paths, strict=True):
        if entry.directory:
            path.mkdir(parents=True, exist_ok=True)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        left = entry.size
        crc = 0
        with path.open("xb") as dest:
            while left:
                if not buf:
                    buf = memoryview(next(chunks, b""))
                    if not buf:
                        raise AttemptError("неполная распаковка, данных меньше ожидаемого")
                    remaining -= len(buf)
                    if remaining < 0:
                        raise UnpackError(_SIZE_LIMIT_MESSAGE)
                piece = buf[:left]
                dest.write(piece)
                crc = zlib.crc32(piece, crc)
                left -= len(piece)
                buf = buf[len(piece):]
        if entry.crc is not None and entry.crc != crc:
            raise AttemptError("не совпала контрольная сумма вложения")
    extra = next(chunks, b"") if not buf else b""
    if len(extra) > remaining:
        raise UnpackError(_SIZE_LIMIT_MESSAGE)
    if buf or extra:
        raise AttemptError("объём данных больше указанного в списке")


def _check_retry(items: list[Entry], known: dict[Path, Entry]) -> None:
    """Резерв не должен потерять уже известные вложения или ослабить проверку CRC."""
    current = {}
    for index, item in enumerate(items):
        if item.directory:
            continue
        path = Path(item.name.replace("\\", "/"))
        old = known.get(path)
        if old is not None:
            if old.size != item.size or (old.crc is not None and item.crc not in (None, old.crc)):
                raise AttemptError("распаковщики указали разные размеры или контрольные суммы")
            if item.crc is None:
                items[index] = replace(item, crc=old.crc)
        current[path] = items[index]
    if known.keys() - current.keys():
        raise AttemptError("список не подтверждает ранее найденные вложения")
    known.update(current)


def _attempt(tool: str, archive: Path, target: Path, remaining: int,
             known: dict[Path, Entry]) -> int:
    with TemporaryDirectory(dir=target.parent, prefix=".unpack-") as folder:
        cwd = Path(folder)
        # Фиксированное имя исключает маски и поиск томов среди соседних файлов.
        source = cwd / ("input" + archive.suffix.lower())
        shutil.copyfile(archive, source)
        listing, stream = commands(tool, source)
        deadline = time.monotonic() + _EXTERNAL_TIMEOUT
        try:
            items = entries(tool, listing, cwd, deadline)
        except AttemptError as error:
            raise ListingError(f"список вложений — {error}") from error
        stage = cwd / "files"
        paths = _paths(items, stage, archive.stem if tool == "unar" else None)
        size = sum(item.size for item in items)
        _add_bytes(0, size, remaining)
        _check_retry(items, known)
        stage.mkdir()
        with closing(output(stream, cwd, deadline)) as chunks:
            _write_stream(items, paths, chunks, remaining)
        remove_office_temp(stage)
        if not any(p.is_file() for p in paths):
            raise AttemptError("нет файлов после распаковки")
        stage.rename(target)
        return size


def _unpack_external(
    archive: Path, target: Path, total: int, max_total_bytes: int
) -> tuple[int, list[str]]:
    """Публикуем только целую проверенную попытку, одним переименованием."""
    rar = archive.suffix.lower() == ".rar"
    tools = ("unrar", "unar", "7z") if rar else ("unar", "7z")
    history = []
    known: dict[Path, Entry] = {}
    for tool in tools:
        if not shutil.which(tool):
            history.append(f"{tool} отсутствует")
            continue
        if tool == "unar" and not shutil.which("lsar"):
            history.append("для unar отсутствует lsar")
            continue
        try:
            size = _attempt(tool, archive, target, max_total_bytes - total, known)
            detail = "резерв, " + ", ".join(history) if history else "первая попытка"
            return total + size, [f"{EXTERNAL_SUCCESS}{tool} ({detail}). Проверьте полноту вручную."]
        except AttemptError as error:
            history.append(f"{tool} — {error}")
            if not rar and not isinstance(error, ListingError):
                break
        except Refusal as error:
            history.append(f"{tool} — {error}")
            break
        except OSError as error:
            history.append(f"{tool} — ошибка файловой системы ({error.strerror})")
            break
    return total, ["архив не распакован: " + ", ".join(history)]


def unpack_all(
    files_dir: Path,
    max_depth: int = _MAX_DEPTH,
    max_total_bytes: int = _MAX_TOTAL_BYTES,
) -> dict[str, list[str]]:
    """Распаковать все архивы под ``files_dir`` и вернуть предупреждения по ним.

    Архивы распаковываются в папку ``<stem>__unpacked`` рядом с собой, поэтому
    вложенные архивы находятся на следующем уровне обхода. Ключи словаря — пути
    архивов относительно ``files_dir`` в posix-виде.

    Args:
        files_dir: Корень рабочей папки с архивами.
        max_depth: Сколько уровней вложенности архивов обрабатывать.
        max_total_bytes: Суммарный лимит объёма распаковки.

    Returns:
        Предупреждения и сообщения об успешной внешней распаковке по архивам.

    Raises:
        UnpackError: При превышении ``max_total_bytes``.
    """
    root = Path(files_dir)
    if root.is_symlink():
        raise UnpackError("Папка распаковки не может быть ссылкой.")
    root.mkdir(parents=True, exist_ok=True)

    warnings: dict[str, list[str]] = {}
    processed: set[Path] = set()
    total = 0

    for _ in range(max(1, max_depth)):
        pending = _archives(root, processed)
        if not pending:
            break

        for archive in pending:
            processed.add(archive)
            target = _target_dir(archive)
            key = archive.relative_to(root).as_posix()

            if archive.is_symlink() or target.is_symlink() or target.exists():
                warnings[key] = [TARGET_CONFLICT]
                continue
            if archive.suffix.lower() == ".zip":
                total, archive_warnings = _unpack_zip(
                    archive, target, total, max_total_bytes
                )
            else:
                total, archive_warnings = _unpack_external(
                    archive, target, total, max_total_bytes
                )

            if archive_warnings:
                warnings.setdefault(key, []).extend(archive_warnings)

    # Архивы, до которых не дошла разрешённая глубина, только помечаются.
    for archive in _archives(root, processed):
        warnings.setdefault(
            archive.relative_to(root).as_posix(),
            [],
        ).append(f"архив не распакован: превышена глубина вложенности {max_depth}")

    return warnings
