"""Имена файлов: кодировка в ZIP, сокращение, служебные файлы."""

from __future__ import annotations

import struct
import unicodedata
import zlib

import pytest

from tender.ingest.names import decode_zip_name, is_service_path, shorten_name


def _unicode_extra(raw: bytes, name: str) -> bytes:
    """Дополнительное поле 0x7075 с именем ``name`` для исходных байтов ``raw``."""
    body = b"\x01" + struct.pack("<I", zlib.crc32(raw)) + name.encode("utf-8")
    return struct.pack("<HH", 0x7075, len(body)) + body


@pytest.mark.parametrize(
    "name", ["том 1.pdf", "тип.pdf", "ток.pdf", "сад.pdf", "Папка/Ведомость ВОР.xlsx"]
)
def test_cp866_name(name: str) -> None:
    """Имя проводника Windows читается верно, даже если байты похожи на UTF-8."""
    assert decode_zip_name(name.encode("cp866"), False) == name


@pytest.mark.parametrize("form", ["NFC", "NFD"])
@pytest.mark.parametrize("flag", [False, True])
@pytest.mark.parametrize(
    "name", ["Ведомость й ё № 1.xlsx", "План «А» — изм.pdf", "том 1.pdf"]
)
def test_utf8_name(name: str, flag: bool, form: str) -> None:
    """UTF-8 читается с отметкой и без неё, «й» и «ё» собираются в один знак."""
    raw = unicodedata.normalize(form, name).encode("utf-8")
    assert decode_zip_name(raw, flag) == name


def test_unicode_extra_field() -> None:
    """Поле 0x7075 действует только для своего имени, обрывок поля не мешает."""
    raw = b"plan.pdf"
    extra = _unicode_extra(raw, "План.pdf")
    assert decode_zip_name(raw, False, extra) == "План.pdf"
    assert decode_zip_name(b"other.pdf", False, extra) == "other.pdf"
    assert decode_zip_name(raw, False, b"\x75") == "plan.pdf"
    assert decode_zip_name(raw, False, extra[:-3]) == "plan.pdf"


def test_shorten_name() -> None:
    """Длинное имя укладывается в предел и не теряет расширение."""
    assert shorten_name("План.pdf") == "План.pdf"

    short = shorten_name("я" * 200 + ".pdf")
    assert len(short.encode("utf-8")) <= 240
    assert short.startswith("яяя")
    assert short.endswith(".pdf")
    assert short != shorten_name("я" * 201 + ".pdf")

    other_format = shorten_name("я" * 200 + ".docx")
    assert other_format.removesuffix(".docx")[-8:] == short.removesuffix(".pdf")[-8:]


@pytest.mark.parametrize(
    "path",
    [
        "~$а.docx",
        "Том/~$а.docx",
        ".~lock.а.xlsx#",
        "Thumbs.db",
        "a/desktop.ini",
        "__MACOSX/а.pdf",
        "Том/.git/x",
        "a\\Thumbs.db",
    ],
)
def test_service_path(path: str) -> None:
    """Скрытые, временные и системные файлы — служебные."""
    assert is_service_path(path)


@pytest.mark.parametrize("path", ["а.pdf", "Том 1/а.pdf", "./а.pdf", "../а.pdf", "А ~$.docx"])
def test_ordinary_path(path: str) -> None:
    """Обычные документы служебными не считаются."""
    assert not is_service_path(path)
