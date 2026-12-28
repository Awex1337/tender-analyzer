"""Тесты распаковки архивов пакета тендера (:mod:`tender.ingest.unpack`)."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from tender.ingest.unpack import (
    UnpackError,
    fix_zip_name,
    is_office_temp,
    is_unsafe_path,
    remove_office_temp,
    unpack_all,
)


class Cp866Info(zipfile.ZipInfo):
    """Запись ZIP, чьё имя записано в cp866 и не помечено UTF-8-флагом."""

    def _encodeFilenameFlags(self) -> tuple[bytes, int]:
        return self.filename.encode("cp866"), self.flag_bits & ~0x800


def make_cp866_zip(path: Path, entries: dict[str, bytes]) -> Path:
    """Создать ZIP с ``entries``, чьи имена уходят в архив как cp866-байты."""
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in entries.items():
            zf.writestr(Cp866Info(name), data)
    return path


def test_fix_zip_name_decodes_unicode_escapes() -> None:
    assert fix_zip_name("#U0420#U0430.txt", 0x800) == "Ра.txt"


def test_fix_zip_name_keeps_plain_name() -> None:
    assert fix_zip_name("abc.txt", 0) == "abc.txt"


def test_fix_zip_name_normalizes_backslashes() -> None:
    assert fix_zip_name("Ведомость\\ВОР.txt", 0x800) == "Ведомость/ВОР.txt"


def test_is_office_temp_detects_temp_and_lock_files() -> None:
    assert is_office_temp("~$отчёт.docx")
    assert is_office_temp("/tmp/x/.~lock.a.xlsx#")
    assert not is_office_temp("a.docx")


def test_remove_office_temp_removes_only_temp_files(tmp_path: Path) -> None:
    (tmp_path / "~$doc.docx").write_text("x", encoding="utf-8")
    (tmp_path / ".~lock.a.xlsx#").write_text("x", encoding="utf-8")
    (tmp_path / "a.docx").write_text("x", encoding="utf-8")

    removed = remove_office_temp(tmp_path)

    assert {path.name for path in removed} == {"~$doc.docx", ".~lock.a.xlsx#"}
    assert not (tmp_path / "~$doc.docx").exists()
    assert not (tmp_path / ".~lock.a.xlsx#").exists()
    assert (tmp_path / "a.docx").exists()


def test_is_unsafe_path_flags_absolute_drive_and_parent() -> None:
    assert is_unsafe_path("/etc/passwd")
    assert is_unsafe_path("C:/tools/a.txt")
    assert is_unsafe_path("a/../../b.txt")
    assert not is_unsafe_path("Ведомость/ВОР.txt")


def test_unpack_all_restores_cp866_names(tmp_path: Path) -> None:
    files_dir = tmp_path / "files"
    files_dir.mkdir()
    make_cp866_zip(
        files_dir / "a.zip",
        {"Ведомость/ВОР изм 2.txt": "текст".encode("utf-8")},
    )

    warnings = unpack_all(files_dir)

    assert warnings == {}
    assert (files_dir / "a__unpacked" / "Ведомость" / "ВОР изм 2.txt").is_file()


def test_unpack_all_handles_nested_archives(tmp_path: Path) -> None:
    files_dir = tmp_path / "files"
    files_dir.mkdir()
    with zipfile.ZipFile(files_dir / "outer.zip", "w") as zf:
        zf.writestr("a.txt", "внутреннее")
    with zipfile.ZipFile(files_dir / "outer.zip", "a") as zf:
        zf.writestr("inner.zip", (files_dir / "outer.zip").read_bytes())

    unpack_all(files_dir)

    assert (files_dir / "outer__unpacked" / "inner__unpacked" / "a.txt").is_file()


def test_unpack_all_skips_unsafe_paths(tmp_path: Path) -> None:
    files_dir = tmp_path / "files"
    files_dir.mkdir()
    with zipfile.ZipFile(files_dir / "a.zip", "w") as zf:
        zf.writestr("../evil.txt", "плохой")

    warnings = unpack_all(files_dir)

    assert not (tmp_path / "evil.txt").exists()
    assert not (files_dir / "evil.txt").exists()
    assert any("небезопасный путь" in line for line in warnings["a.zip"])


def test_unpack_all_raises_on_size_limit(tmp_path: Path) -> None:
    files_dir = tmp_path / "files"
    files_dir.mkdir()
    with zipfile.ZipFile(files_dir / "a.zip", "w") as zf:
        zf.writestr("big.txt", "x" * 100)

    with pytest.raises(UnpackError):
        unpack_all(files_dir, max_total_bytes=10)


def test_unpack_all_reports_missing_extractor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files_dir = tmp_path / "files"
    files_dir.mkdir()
    (files_dir / "x.rar").write_bytes(b"")
    monkeypatch.setattr("tender.ingest.unpack.shutil.which", lambda name: None)

    warnings = unpack_all(files_dir)

    assert warnings["x.rar"] == ["архив не распакован: unrar отсутствует, unar отсутствует, 7z отсутствует"]
