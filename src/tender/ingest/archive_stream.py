"""Чтение списка и потока RAR/7Z. Утилитам не поручаем запись вложений на диск."""

from __future__ import annotations

import json
import os
import re
import selectors
import signal
import stat
import subprocess
import time
from collections.abc import Iterator
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

_MAX_LIST = 32 * 1024**2
_PASSWORD = "нужен пароль"
_VOLUME = "многотомный архив, проверьте комплект томов"
_LINK = "небезопасная ссылка или специальный файл"


class AttemptError(Exception):
    """Можно прочитать архив другим инструментом."""


class ListingError(AttemptError):
    """Не удалось получить список вложений."""


class Refusal(Exception):
    """Нельзя продолжать распаковку этого архива."""


@dataclass(frozen=True)
class Entry:
    name: str
    size: int
    crc: int | None
    directory: bool = False


def commands(tool: str, archive: Path) -> tuple[list[str], list[str]]:
    """Список и данные в одном порядке, без запросов, рекурсии и записи по путям архива."""
    source = str(archive)
    if tool == "unrar":
        switches = ["-cfg-", "-p-", "-c-", "-@-", source]
        return (["unrar", "lt", *switches],
                ["unrar", "p", "-ierr", "-idq", "-idp", *switches])
    if tool == "unar":
        return (["lsar", "-j", "-jss", "-nr", source],
                ["unar", "-q", "-s", "-nr", "-o", "-", source])
    return (["7z", "l", "-slt", "--", source],
            ["7z", "x", "-so", "-y", "--", source])


def _failure(tool: str, code: int, detail: bytes) -> None:
    text = detail.decode("utf-8", "replace").lower()
    if "password" in text or (tool == "unrar" and code == 11):
        raise Refusal(_PASSWORD)
    if "next volume" in text or "missing volume" in text:
        raise Refusal(_VOLUME)
    if any(word in text for word in ("unsafe path", "path traversal", "symbolic link")):
        raise Refusal("небезопасный путь или ссылка")
    if "unable to determine current user name" in text:
        reason = "не удалось определить пользователя для чтения списка"
    elif "unsupported method" in text or "unknown method" in text:
        reason = "метод сжатия не поддерживается"
    elif (tool == "unrar" and code == 3) or any(word in text for word in (
            "corrupt", "crc failed", "checksum error", "unexpected end", "data error", "headers error"
    )):
        reason = "признаки повреждения архива"
    elif "archive parsing failed" in text:
        reason = "не удалось разобрать архив"
    elif code == 0:
        reason = "утилита выдала предупреждение"
    else:
        reason = "ошибка утилиты"
    raise AttemptError(f"{reason} (код {code})")


def output(args: list[str], cwd: Path, deadline: float, *, listing=False) -> Iterator[bytes]:
    """Ограничиваем оба канала, включая зависание после закрытия stdout."""
    diagnostic = bytearray()
    header = bytearray()
    size = 0
    try:
        proc = subprocess.Popen(
            args, cwd=cwd, start_new_session=True, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env={"PATH": os.environ.get("PATH", os.defpath), "LC_ALL": "C.UTF-8",
                 "HOME": str(cwd), "TMPDIR": str(cwd)},
        )
    except OSError as error:
        raise AttemptError(f"не удалось запустить {args[0]} ({error.strerror})") from error

    with proc, selectors.DefaultSelector() as poll:
        try:
            poll.register(proc.stdout, selectors.EVENT_READ)
            poll.register(proc.stderr, selectors.EVENT_READ)
            while poll.get_map():
                left = deadline - time.monotonic()
                if left <= 0 or not (ready := poll.select(left)):
                    raise AttemptError("таймаут")
                for key, _ in ready:
                    chunk = os.read(key.fd, 65536)
                    if not chunk:
                        poll.unregister(key.fd)
                    elif key.fileobj is proc.stderr:
                        diagnostic.extend(chunk[:max(0, 65536 - len(diagnostic))])
                    else:
                        size += len(chunk)
                        if listing and size > _MAX_LIST:
                            raise Refusal("список вложений превышает 32 МиБ")
                        if listing and args[0] == "7z":
                            # Запрос пароля и ошибки заголовка 7z пишет в stdout.
                            header.extend(chunk[:max(0, 8192 - len(header))])
                        yield chunk
            code = proc.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired as error:
            raise AttemptError("таймаут") from error
        finally:
            if proc.returncode is None:
                with suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
    if code or diagnostic.strip():
        _failure(args[0], code, diagnostic + header.partition(b"----------")[0])


def _lsar(data: str) -> Iterator[Entry]:
    report = json.loads(data)
    props = report.get("lsarProperties", {})
    if props.get("XADVolumeScanningFailed") or len(props.get("XADVolumes", [])) > 1:
        raise Refusal(_VOLUME)
    if props.get("XADIsEncrypted"):
        raise Refusal(_PASSWORD)
    if report.get("lsarError"):
        raise AttemptError("неполный список вложений")
    for item in report["lsarContents"]:
        if item.get("XADIsEncrypted"):
            raise Refusal(_PASSWORD)
        if item.get("RARFlags", 0) & 3:
            raise Refusal(_VOLUME)
        mode = stat.S_IFMT(item.get("XADPosixPermissions", 0))
        if (mode not in (0, stat.S_IFREG, stat.S_IFDIR)
                or item.get("XADIsLink") or item.get("XADIsHardLink") or "XADLinkDestination" in item):
            raise Refusal(_LINK)
        if item.get("XADIsCorrupted"):
            raise AttemptError("признаки повреждения вложения")
        folder = bool(item.get("XADIsDirectory"))
        yield Entry(item["XADFileName"], 0 if folder else item["XADFileSize"],
                    item.get("RAR5CRC32", item.get("RARCRC32", item.get("7zCRC32"))), folder)


def _technical(data: str, rar: bool) -> Iterator[Entry]:
    """Технический список UNRAR lt или 7z l -slt. Не угадываем пропущенные поля."""
    if rar:
        header, _, body = data.partition("\n\n        Name: ")
        if re.search(r"^Details: .*volume", header, re.M | re.I):
            raise Refusal(_VOLUME)
        if body:
            body = "        Name: " + body
    else:
        header, _, body = data.partition("\n----------\n")
        if "ERRORS:" in header or "WARNINGS:" in header:
            raise AttemptError("ошибка или предупреждение в заголовке 7z")
        if "Multivolume = +" in header:
            raise Refusal(_VOLUME)
    for block in body.strip("\n").split("\n\n"):
        if not block:
            continue
        fields = {}
        for line in block.split("\n"):
            key, sep, value = line.lstrip().partition(": " if rar else " = ")
            if not sep or key in fields:
                raise ValueError
            fields[key] = value
        if "encrypted" in fields.get("Flags", "") or fields.get("Encrypted") == "+":
            raise Refusal(_PASSWORD)
        if ("Pack-CRC32" in fields or fields.get("Split Before") == "+"
                or fields.get("Split After") == "+"):
            raise Refusal(_VOLUME)
        attrs = fields.get("Attributes", "")
        if (fields.get("Type", "File") not in ("File", "Directory")
                or fields.get("Symbolic Link") or fields.get("Hard Link") or fields.get("Copy Link")
                or re.search(r"(?:^| )[lbcps][rwxstST-]{9}", attrs)):
            raise Refusal(_LINK)
        folder = (fields.get("Type") == "Directory" or fields.get("Folder") == "+"
                  or attrs.startswith("D"))
        crc = fields.get("CRC32" if rar else "CRC")
        yield Entry(fields["Name" if rar else "Path"], 0 if folder else int(fields["Size"]),
                    int(crc, 16) if crc else None, folder)


def entries(tool: str, args: list[str], cwd: Path, deadline: float) -> list[Entry]:
    data = b"".join(output(args, cwd, deadline, listing=True))
    try:
        text = data.decode("utf-8")
        items = list(_lsar(text) if tool == "unar" else _technical(text, tool == "unrar"))
        if not all(isinstance(item.name, str) and type(item.size) is int and item.size >= 0
                   for item in items):
            raise ValueError
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as error:
        raise AttemptError("не удалось проверить список вложений") from error
    if not any(not item.directory for item in items):
        raise AttemptError("список файлов пуст")
    return items
