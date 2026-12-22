"""Пути загруженных файлов внутри ``raw``."""

from __future__ import annotations

import pytest

from tender.upload_paths import upload_paths


@pytest.mark.parametrize(
    ("names", "expected"),
    [
        (["Тендер/raw/Том 1/а.pdf", "Тендер/raw/б.pdf"], ["Том 1/а.pdf", "б.pdf"]),
        (
            ["Тендер/а.pdf", "Тендер/Thumbs.db", "Тендер/.git/x", "Тендер/~$а.docx"],
            ["а.pdf", None, None, None],
        ),
        (["а.pdf", "а.pdf", "а.pdf"], ["а.pdf", "а (2).pdf", "а (3).pdf"]),
        (["Т/1/а.pdf", "Т/2/а.pdf"], ["1/а.pdf", "2/а.pdf"]),
        (["C:\\папка\\а.pdf", "/etc/б.pdf", "x/../../в.pdf"], ["а.pdf", "б.pdf", "в.pdf"]),
        (["Т/Том/а", "Т/Том/а"], ["а", "а (2)"]),
        (["Thumbs.db"], [None]),
        ([], []),
    ],
)
def test_upload_paths(names: list[str], expected: list[str | None]) -> None:
    """Общие папки убираются, служебные файлы пропускаются, повторы нумеруются."""
    assert upload_paths(names) == expected


def test_long_folder_is_shortened() -> None:
    """Имя папки укладывается в предел Linux."""
    path = upload_paths(["Т/" + "я" * 200 + "/а.pdf", "Т/б.pdf"])[0]
    assert path is not None
    assert len(path.split("/")[0].encode("utf-8")) <= 240
