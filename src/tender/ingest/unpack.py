"""Распаковка архивов пакета тендера в рабочую папку ``files/``.

Модуль работает на стандартной библиотеке: ``zipfile`` для ZIP-архивов и
внешние утилиты ``unar``/``7z`` (через :mod:`subprocess`) для RAR и 7Z. Имена
файлов внутри ZIP починяются (UTF-8, cp866, ``#UXXXX``) и сокращаются до предела
Linux, небезопасные пути и служебные файлы отбрасываются, суммарный объём
распаковки ограничен. Повреждённый или зашифрованный файл не мешает остальным.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import zipfile
import zlib
from pathlib import Path

from tender.ingest.names import decode_zip_name, is_service_path, shorten_name

__all__ = [
    "ARCHIVE_EXTS",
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


def _dir_size(target: Path) -> int:
    """Суммарный размер файлов внутри ``target``."""
    if not target.is_dir():
        return 0
    return sum(
        candidate.stat().st_size
        for candidate in target.rglob("*")
        if candidate.is_file()
    )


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


def _unpack_external(
    archive: Path, target: Path, total: int, max_total_bytes: int
) -> tuple[int, list[str]]:
    """Распаковать RAR/7Z внешней утилитой; вернуть новый объём и предупреждения."""
    target.mkdir(parents=True, exist_ok=True)

    if shutil.which("unar"):
        command = ["unar", "-q", "-o", str(target), str(archive)]
    elif shutil.which("7z"):
        command = ["7z", "x", "-y", f"-o{target}", str(archive)]
    else:
        return total, ["архив не распакован: нет unar/7z"]

    try:
        completed = subprocess.run(
            command, capture_output=True, timeout=_EXTERNAL_TIMEOUT
        )
    except subprocess.TimeoutExpired:
        return total, [f"ошибка распаковки: таймаут {_EXTERNAL_TIMEOUT} c"]

    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", "replace").strip()
        return total, [f"ошибка распаковки: {detail or completed.returncode}"]

    total = _add_bytes(total, _dir_size(target), max_total_bytes)
    remove_office_temp(target)
    return total, []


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
        Предупреждения по каждому архиву, у которого они возникли.

    Raises:
        UnpackError: При превышении ``max_total_bytes``.
    """
    root = Path(files_dir)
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
