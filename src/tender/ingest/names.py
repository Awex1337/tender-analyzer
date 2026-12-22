"""Имена файлов пакета тендера: кодировка в ZIP, длина и служебные файлы.

Модуль состоит из чистых функций на стандартной библиотеке: на диск он не
обращается и глобального состояния не держит.
"""

from __future__ import annotations

import hashlib
import re
import struct
import unicodedata
import zlib
from pathlib import PurePosixPath

__all__ = ["decode_zip_name", "is_service_path", "shorten_name"]

# Тег дополнительного поля ZIP «Info-ZIP Unicode Path».
_UNICODE_PATH_TAG = 0x7075

# Заголовок записи дополнительного поля (тег, размер) и начало её данных (версия, CRC32).
_EXTRA_HEADER = struct.Struct("<HH")
_UNICODE_PATH_HEADER = struct.Struct("<BI")

# Обычные знаки имени: ASCII, латиница, кириллица и типографские знаки. Имя в cp866
# бывает случайно верным UTF-8 («том» читается как стрелка), и такие знаки его выдают.
_ORDINARY_RE = re.compile(
    "[\x20-\x7e\u00a0\u00c0-\u024f\u0400-\u04ff№«»„“”‘’–—…°·×§±]*"
)

# Самое длинное расширение, которое сохраняется при сокращении имени, байт.
_MAX_SUFFIX_BYTES = 20

# Сколько знаков хеша добавляется к сокращённому имени.
_HASH_LEN = 8

# Служебные файлы и папки Windows и macOS в нижнем регистре.
_SERVICE_NAMES = frozenset({"thumbs.db", "desktop.ini", "__macosx"})

# Начало имени служебного файла: скрытые файлы и временные файлы Office.
_SERVICE_PREFIXES = (".", "~$")

# Части пути, которые ничего не говорят о самом файле.
_NEUTRAL_PARTS = frozenset({"", ".", ".."})


def _nfc(text: str) -> str:
    """Собрать «й» и «ё» из двух знаков в один: архивы macOS хранят их раздельно."""
    return unicodedata.normalize("NFC", text)


def _unicode_path(raw: bytes, extra: bytes) -> str | None:
    """Имя из дополнительного поля 0x7075 или ``None``, если поля нет или оно негодно.

    Поле действует, только если записанный в нём CRC32 совпал с CRC32 исходных
    байтов имени: иначе архив меняли программой, которая о поле не знает.
    """
    offset = 0
    while offset + _EXTRA_HEADER.size <= len(extra):
        tag, size = _EXTRA_HEADER.unpack_from(extra, offset)
        offset += _EXTRA_HEADER.size
        data = extra[offset : offset + size]
        offset += size
        if tag != _UNICODE_PATH_TAG:
            continue
        if len(data) < size or size < _UNICODE_PATH_HEADER.size:
            return None
        version, crc = _UNICODE_PATH_HEADER.unpack_from(data)
        if version != 1 or crc != zlib.crc32(raw):
            return None
        try:
            return data[_UNICODE_PATH_HEADER.size :].decode("utf-8")
        except UnicodeDecodeError:
            return None
    return None


def decode_zip_name(raw: bytes, utf8_flag: bool, extra: bytes = b"") -> str:
    """Прочитать имя записи ZIP-архива.

    Порядок: отметка UTF-8, дополнительное поле с именем в UTF-8, UTF-8 без
    отметки (только если получились обычные знаки), иначе cp866.

    Args:
        raw: Исходные байты имени.
        utf8_flag: Стоит ли у записи отметка UTF-8 (бит 0x800).
        extra: Дополнительное поле записи; повреждённое поле пропускается.

    Returns:
        Имя, приведённое к NFC.
    """
    if utf8_flag:
        return _nfc(raw.decode("utf-8", "replace"))

    from_extra = _unicode_path(raw, extra)
    if from_extra is not None:
        return _nfc(from_extra)

    try:
        text = _nfc(raw.decode("utf-8"))
    except UnicodeDecodeError:
        text = None
    if text is not None and _ORDINARY_RE.fullmatch(text):
        return text
    return _nfc(raw.decode("cp866"))


def shorten_name(name: str, limit: int = 240) -> str:
    """Сократить одну часть пути до ``limit`` байт UTF-8.

    Linux не принимает имена длиннее 255 байт, а русская буква занимает два.
    Расширение сохраняется, к основе добавляется короткий хеш, чтобы два длинных
    имени не совпали. Хеш берётся от имени без расширения: один документ в двух
    форматах получает одинаковую пометку.

    Args:
        name: Имя файла или папки без разделителей пути.
        limit: Предел длины в байтах.

    Returns:
        Исходное имя, если оно укладывается в предел, иначе сокращённое.
    """
    if len(name.encode("utf-8")) <= limit:
        return name

    suffix = PurePosixPath(name).suffix
    if len(suffix.encode("utf-8")) > _MAX_SUFFIX_BYTES:
        suffix = ""
    stem = name.removesuffix(suffix)
    encoded = stem.encode("utf-8")
    tail = f"~{hashlib.sha256(encoded).hexdigest()[:_HASH_LEN]}{suffix}"
    room = max(0, limit - len(tail.encode("utf-8")))
    return encoded[:room].decode("utf-8", "ignore").rstrip(" .") + tail


def is_service_path(path: str) -> bool:
    """True, когда файл или любая папка пути служебные: скрытые, Office, Windows, macOS."""
    for part in re.split(r"[/\\]", path):
        if part in _NEUTRAL_PARTS:
            continue
        if part.startswith(_SERVICE_PREFIXES) or part.lower() in _SERVICE_NAMES:
            return True
    return False
