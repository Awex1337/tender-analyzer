"""Тесты конвертации устаревших форматов через LibreOffice."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from tender.ingest import convert as convert_module
from tender.ingest.convert import (
    CONVERT_MAP,
    ConversionError,
    ConversionResult,
    convert_all,
    convert_file,
    find_soffice,
)

# RTF-документ, который точно открывается LibreOffice.
_RTF = b"{\\rtf1 Hello world}"


def _fake_run_factory() -> tuple[list[list[str]], object]:
    """Фейковый ``subprocess.run``: создаёт ожидаемый файл в ``--outdir``."""
    calls: list[list[str]] = []

    def run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        calls.append(cmd)
        outdir = Path(cmd[cmd.index("--outdir") + 1])
        fmt = cmd[cmd.index("--convert-to") + 1]
        source = Path(cmd[-1])
        (outdir / f"{source.stem}.{fmt}").write_bytes(b"x")
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    return calls, run


def _failing_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
    """Фейковый ``subprocess.run``, возвращающий ненулевой код возврата."""
    return subprocess.CompletedProcess(cmd, 1, b"", b"broken")


def test_convert_map_covers_expected_formats() -> None:
    assert CONVERT_MAP == {
        ".doc": "docx",
        ".rtf": "docx",
        ".odt": "docx",
        ".xls": "xlsx",
        ".ods": "xlsx",
    }


def test_find_soffice_returns_none_when_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(convert_module.shutil, "which", lambda name: None)
    assert find_soffice() is None


def test_no_soffice_reports_warning_and_keeps_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(convert_module.shutil, "which", lambda name: None)
    source = tmp_path / "a.doc"
    source.write_bytes(b"legacy")

    results = convert_all(tmp_path)

    assert results == [
        ConversionResult(
            source="a.doc", target=None, warning="не сконвертирован: нет soffice"
        )
    ]
    assert source.read_bytes() == b"legacy"


def test_convert_all_creates_targets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(convert_module.shutil, "which", lambda name: "/fake/soffice")
    calls, run = _fake_run_factory()
    monkeypatch.setattr(convert_module.subprocess, "run", run)

    (tmp_path / "a.doc").write_bytes(b"legacy")
    (tmp_path / "b.xls").write_bytes(b"legacy")

    results = convert_all(tmp_path)

    assert [(item.source, item.target, item.warning) for item in results] == [
        ("a.doc", "a.docx", None),
        ("b.xls", "b.xlsx", None),
    ]
    assert (tmp_path / "a.docx").read_bytes() == b"x"
    assert (tmp_path / "b.xlsx").read_bytes() == b"x"
    # Исходники остаются на месте.
    assert (tmp_path / "a.doc").is_file()
    assert (tmp_path / "b.xls").is_file()
    # Профиль изолирован и лежит во временной папке.
    assert len(calls) == 2
    assert any("-env:UserInstallation=file:" in part for part in calls[0])


def test_convert_all_skips_office_temp_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(convert_module.shutil, "which", lambda name: "/fake/soffice")
    _, run = _fake_run_factory()
    monkeypatch.setattr(convert_module.subprocess, "run", run)

    (tmp_path / "~$a.doc").write_bytes(b"temp")
    (tmp_path / ".~lock.a.doc").write_bytes(b"lock")

    assert convert_all(tmp_path) == []


def test_convert_file_collision_keeps_existing_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(convert_module.shutil, "which", lambda name: "/fake/soffice")
    _, run = _fake_run_factory()
    monkeypatch.setattr(convert_module.subprocess, "run", run)

    (tmp_path / "a.doc").write_bytes(b"legacy")
    (tmp_path / "a.docx").write_bytes(b"original")

    results = convert_all(tmp_path)

    assert [(item.source, item.target) for item in results] == [
        ("a.doc", "a__converted.docx")
    ]
    assert (tmp_path / "a.docx").read_bytes() == b"original"
    assert (tmp_path / "a__converted.docx").read_bytes() == b"x"


def test_convert_file_reports_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(convert_module.shutil, "which", lambda name: "/fake/soffice")
    monkeypatch.setattr(convert_module.subprocess, "run", _failing_run)
    source = tmp_path / "a.doc"
    source.write_bytes(b"legacy")

    with pytest.raises(ConversionError):
        convert_file(source, "/fake/soffice")

    results = convert_all(tmp_path)
    assert results[0].target is None
    assert results[0].warning is not None
    assert results[0].warning.startswith("ошибка конвертации")


def test_convert_file_reports_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        raise subprocess.TimeoutExpired(cmd, 1)

    monkeypatch.setattr(convert_module.subprocess, "run", run)
    source = tmp_path / "a.doc"
    source.write_bytes(b"legacy")

    with pytest.raises(ConversionError):
        convert_file(source, "/fake/soffice", timeout=1)


def test_convert_file_rejects_unknown_extension(tmp_path: Path) -> None:
    source = tmp_path / "a.txt"
    source.write_bytes(b"text")

    with pytest.raises(ConversionError):
        convert_file(source, "/fake/soffice")


@pytest.mark.skipif(shutil.which("soffice") is None, reason="нет soffice")
def test_real_conversion_of_doc_to_docx(tmp_path: Path) -> None:
    from docx import Document

    src = tmp_path / "src"
    src.mkdir()

    rtf = src / "sample.rtf"
    rtf.write_bytes(_RTF)

    completed = subprocess.run(
        [
            shutil.which("soffice"),
            "--headless",
            "--convert-to",
            "doc",
            "--outdir",
            str(src),
            str(rtf),
        ],
        capture_output=True,
        timeout=180,
    )
    assert completed.returncode == 0

    doc = src / "sample.doc"
    assert doc.is_file()

    work = tmp_path / "work"
    work.mkdir()
    shutil.move(str(doc), str(work / "sample.doc"))

    results = convert_all(work)

    assert [(item.source, item.target, item.warning) for item in results] == [
        ("sample.doc", "sample.docx", None)
    ]
    document = Document(str(work / "sample.docx"))
    assert "Hello world" in "\n".join(paragraph.text for paragraph in document.paragraphs)
