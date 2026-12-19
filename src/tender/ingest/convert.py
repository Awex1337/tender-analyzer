"""Конвертация устаревших форматов пакета тендера в открытые через LibreOffice.

Модуль вызывает внешнюю утилиту ``soffice``/``libreoffice`` в headless-режиме с
изолированным профилем, поэтому параллельные запуски не конфликтуют. Исходные
файлы не изменяются и не удаляются: рядом с ними появляется файл нового формата,
а при коллизии имён — файл с суффиксом ``__converted``.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "CONVERT_MAP",
    "ConversionError",
    "ConversionResult",
    "convert_all",
    "convert_file",
    "find_soffice",
]

# Расширения, которые конвертируются, и целевые форматы.
CONVERT_MAP: dict[str, str] = {
    ".doc": "docx",
    ".rtf": "docx",
    ".odt": "docx",
    ".xls": "xlsx",
    ".ods": "xlsx",
}

# Служебные файлы Office: временные файлы и файлы блокировок LibreOffice.
_OFFICE_TEMP_PREFIXES = ("~$", ".~lock")

# Суффикс имени при коллизии с уже существующим файлом.
_COLLISION_SUFFIX = "__converted"

# Таймаут одного запуска LibreOffice, секунд.
_DEFAULT_TIMEOUT = 180


class ConversionError(Exception):
    """Конвертация не удалась: ошибка утилиты, таймаут или пустой результат."""


@dataclass
class ConversionResult:
    """Итог конвертации одного файла.

    Attributes:
        source: Путь исходника относительно ``files_dir`` в posix-виде.
        target: Путь созданного файла относительно ``files_dir``; ``None`` при неудаче.
        warning: Текст предупреждения; ``None`` при успехе.
    """

    source: str
    target: str | None
    warning: str | None


def find_soffice() -> str | None:
    """Путь к утилитам LibreOffice или ``None``, если она не установлена."""
    return shutil.which("soffice") or shutil.which("libreoffice")


def _is_office_temp(name: str) -> bool:
    """True, когда ``name`` — временный файл Office или файл блокировки."""
    return Path(name).name.startswith(_OFFICE_TEMP_PREFIXES)


def _convertible(files_dir: Path) -> list[Path]:
    """Файлы с конвертируемыми расширениями под ``files_dir``, отсортированные по пути."""
    root = Path(files_dir)
    found = [
        candidate
        for candidate in root.rglob("*")
        if candidate.is_file()
        and candidate.suffix.lower() in CONVERT_MAP
        and not _is_office_temp(candidate.name)
    ]
    return sorted(found)


def _relative(root: Path, path: Path) -> str:
    """Путь ``path`` относительно ``root`` в posix-виде."""
    return path.relative_to(root).as_posix()


def convert_file(path: Path, soffice: str, timeout: int = _DEFAULT_TIMEOUT) -> Path:
    """Сконвертировать ``path`` в открытый формат и вернуть путь результата.

    LibreOffice запускается с изолированным профилем во временной папке, поэтому
    профиль и промежуточные файлы не остаются на диске.

    Args:
        path: Исходный файл одного из расширений :data:`CONVERT_MAP`.
        soffice: Путь к утилите LibreOffice.
        timeout: Сколько секунд ждать завершения утилиты.

    Returns:
        Путь созданного файла рядом с исходным.

    Raises:
        ConversionError: Расширение не поддерживается, утилита вернула ошибку,
            истёк таймаут или результат не появился.
        FileNotFoundError: Исходного файла не существует.
    """
    source = Path(path)
    fmt = CONVERT_MAP.get(source.suffix.lower())
    if fmt is None:
        raise ConversionError(f"не поддерживаемый формат: {source.suffix}")

    expected_name = f"{source.stem}.{fmt}"

    with tempfile.TemporaryDirectory() as workdir:
        work = Path(workdir)
        out = work / "out"
        profile = work / "profile"
        out.mkdir(parents=True, exist_ok=True)
        profile.mkdir(parents=True, exist_ok=True)

        command = [
            soffice,
            f"-env:UserInstallation={profile.as_uri()}",
            "--headless",
            "--convert-to",
            fmt,
            "--outdir",
            str(out),
            str(source),
        ]

        try:
            completed = subprocess.run(
                command, capture_output=True, timeout=timeout
            )
        except subprocess.TimeoutExpired:
            raise ConversionError(
                f"таймаут конвертации {timeout} c: {source.name}"
            ) from None

        if completed.returncode != 0:
            detail = completed.stderr.decode("utf-8", "replace").strip()
            raise ConversionError(
                f"код возврата {completed.returncode}: {detail or source.name}"
            )

        produced = out / expected_name
        if not produced.is_file():
            raise ConversionError(f"результат не создан: {expected_name}")

        target = source.parent / expected_name
        if target.exists():
            target = source.parent / f"{source.stem}{_COLLISION_SUFFIX}.{fmt}"

        shutil.move(str(produced), str(target))
        return target


def convert_all(files_dir: Path, timeout: int = _DEFAULT_TIMEOUT) -> list[ConversionResult]:
    """Сконвертировать все поддерживаемые файлы под ``files_dir``.

    Ошибки по каждому файлу собираются в :class:`ConversionResult` и не
    прерывают обход остальных.

    Args:
        files_dir: Корень рабочей папки с файлами пакета тендера.
        timeout: Сколько секунд ждать завершения одного запуска LibreOffice.

    Returns:
        По одному результату на каждый конвертируемый файл, в отсортированном
        по пути порядке.
    """
    root = Path(files_dir)
    pending = _convertible(root)
    if not pending:
        return []

    soffice = find_soffice()
    if soffice is None:
        return [
            ConversionResult(
                source=_relative(root, candidate),
                target=None,
                warning="не сконвертирован: нет soffice",
            )
            for candidate in pending
        ]

    results: list[ConversionResult] = []
    for candidate in pending:
        source = _relative(root, candidate)
        try:
            target = convert_file(candidate, soffice, timeout)
        except ConversionError as error:
            results.append(
                ConversionResult(
                    source=source, target=None, warning=f"ошибка конвертации: {error}"
                )
            )
        else:
            results.append(
                ConversionResult(
                    source=source, target=_relative(root, target), warning=None
                )
            )
    return results
