"""Коды букв в UTF-8 вместо Юникода (придуманный лист)."""

from __future__ import annotations

from pathlib import Path

from tender.pdf.text_repair import _join, decode_char, repaired_words


def test_decode_char() -> None:
    """Байты UTF-8 превращаются в букву, обычные коды не меняются."""
    assert [decode_char(code) for code in (0xD09F, 0xD180, 0xE28496)] == ["П", "р", "№"]
    assert [decode_char(code) for code in (ord("7"), ord("П"), 0)] == ["7", "П", ""]


def test_join_splits_by_space_gap_and_line() -> None:
    boxes = [("П", 0, 0), ("о", 6, 0), (" ", 12, 0), ("д", 18, 0), ("7", 60, 0), ("я", 66, 30)]
    chars = [(char, (float(x), float(y), float(x + 6), float(y + 10))) for char, x, y in boxes]
    words = _join(chars)
    assert [word.text for word in words] == ["По", "д", "7", "я"]
    assert (words[0].x0, words[0].x1) == (0.0, 12.0)


def test_unreadable_file_is_not_repaired(tmp_path: Path) -> None:
    """Повреждённый файл не роняет разбор."""
    broken = tmp_path / "a.pdf"
    broken.write_bytes(b"%PDF-1.4 broken")
    assert repaired_words(broken, 1) is None
