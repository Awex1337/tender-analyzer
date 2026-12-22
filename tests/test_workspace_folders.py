"""Создание тендера из папки с подпапками."""

from __future__ import annotations

import io
from pathlib import Path

import pytest

from tender.workspace import create_tender


def test_subfolders_are_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Подпапки сохраняются, одинаковые имена не сталкиваются, служебные пропущены."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    slug = create_tender(
        "Проба",
        [
            ("П/1/а.pdf", io.BytesIO(b"1")),
            ("П/2/а.pdf", io.BytesIO(b"2")),
            ("П/Thumbs.db", io.BytesIO(b"3")),
        ],
    )

    raw = tmp_path / "tenders" / slug / "raw"
    names = sorted(p.relative_to(raw).as_posix() for p in raw.rglob("*") if p.is_file())
    assert names == ["1/а.pdf", "2/а.pdf"]
    assert (raw / "2" / "а.pdf").read_bytes() == b"2"


def test_only_service_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Из одних служебных файлов тендер не создаётся."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    with pytest.raises(ValueError, match="Добавьте файлы тендера"):
        create_tender("Проба", [("П/Thumbs.db", io.BytesIO(b"3"))])
    assert not (tmp_path / "tenders").exists()
