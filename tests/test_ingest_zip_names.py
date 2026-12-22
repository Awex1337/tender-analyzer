"""Распаковка ZIP: имена, небезопасные пути, пароли и повреждённые файлы."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

from tender.ingest.unpack import unpack_all

_LONG_NAME = "я" * 200 + ".txt"


class _RawInfo(zipfile.ZipInfo):
    """Запись архива, имя которой пишется готовыми байтами без отметки UTF-8."""

    raw = b""

    def _encodeFilenameFlags(self) -> tuple[bytes, int]:  # noqa: N802 - имя из zipfile
        return self.raw, self.flag_bits & ~0x800


def _zip_with_names(path: Path, names: list[bytes]) -> None:
    """Архив с файлами, имена которых заданы байтами."""
    with zipfile.ZipFile(path, "w") as archive:
        for number, raw in enumerate(names):
            info = _RawInfo(f"x{number}")
            info.raw = raw
            archive.writestr(info, b"1")


def test_names_and_unsafe_paths(tmp_path: Path) -> None:
    """Имена читаются в обеих кодировках, за папку распаковки ничего не пишется."""
    files = tmp_path / "files"
    files.mkdir()
    _zip_with_names(
        files / "a.zip",
        [
            "Папка/том 1.txt".encode("cp866"),
            "Папка/Ведомость.txt".encode("utf-8"),
            b"__MACOSX/._x.txt",
            _LONG_NAME.encode("utf-8"),
            b"../../vne/",
            b"../evil.txt",
        ],
    )

    warnings = unpack_all(files)["a.zip"]

    target = files / "a__unpacked"
    assert (target / "Папка" / "том 1.txt").is_file()
    assert (target / "Папка" / "Ведомость.txt").is_file()
    assert not (target / "__MACOSX").exists()
    assert not (tmp_path / "vne").exists()
    assert not (tmp_path.parent / "vne").exists()
    assert not list(files.rglob("evil.txt"))
    assert f"имя сокращено: {_LONG_NAME}" in warnings
    assert "пропущен небезопасный путь: ../../vne/" in warnings
    assert len(list(files.rglob("яя*.txt"))) == 1


def test_damaged_entry_does_not_stop_others(tmp_path: Path) -> None:
    """Повреждённый файл пропускается с предупреждением, остальные на месте."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("a.txt", b"AAAABBBB")
        archive.writestr("b.txt", b"ok")
    data = buffer.getvalue().replace(b"AAAABBBB", b"AAAACCCC", 1)
    (tmp_path / "a.zip").write_bytes(data)

    assert unpack_all(tmp_path) == {"a.zip": ["не распакован: a.txt: файл повреждён"]}
    assert not (tmp_path / "a__unpacked" / "a.txt").exists()
    assert (tmp_path / "a__unpacked" / "b.txt").read_bytes() == b"ok"


def test_password(tmp_path: Path) -> None:
    """О файле с паролем говорится прямо."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("a.txt", b"1")
    data = bytearray(buffer.getvalue())
    data[6] |= 1
    data[data.find(b"PK\x01\x02") + 8] |= 1
    (tmp_path / "a.zip").write_bytes(data)

    assert unpack_all(tmp_path) == {"a.zip": ["не распакован: a.txt: нужен пароль"]}
