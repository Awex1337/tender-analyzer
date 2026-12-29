"""Модели описи документов пакета тендера и их JSON-персистентность."""

from __future__ import annotations

import hashlib
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

__all__ = [
    "INGEST_PENDING",
    "DocType",
    "copies_match",
    "DocumentRecord",
    "Inventory",
    "load_inventory",
    "save_inventory",
    "sha256_file",
]

# Размер куска при подсчёте хеша файла.
_CHUNK_SIZE = 1024 * 1024

INGEST_PENDING = ".ingest-pending"


class DocType(str, Enum):
    """Тип документа пакета тендера."""

    VOR = "VOR"
    TECH_PART = "TECH_PART"
    SPEC_DRAWING = "SPEC_DRAWING"
    QUESTIONNAIRE = "QUESTIONNAIRE"
    ESTIMATE = "ESTIMATE"
    PNR_PROGRAM = "PNR_PROGRAM"
    PROCUREMENT = "PROCUREMENT"
    PROJECT_SECTION = "PROJECT_SECTION"
    REFERENCE = "REFERENCE"
    ANSWER_BOOK = "ANSWER_BOOK"
    ARCHIVE = "ARCHIVE"
    UNKNOWN = "UNKNOWN"


class DocumentRecord(BaseModel):
    """Одна запись описи: файл пакета тендера и признаки его разбора."""

    path: str
    ext: str
    size: int
    sha256: str
    pages: int | None = None
    has_text_layer: bool | None = None
    scan_pages: list[int] = Field(default_factory=list)
    mojibake_ratio: float | None = None
    needs_encoding_fix: bool = False
    #: Страницы со спецификациями, если документ признан нужным только по ним: остальные не разбираются.
    spec_pages: list[int] = Field(default_factory=list)
    #: Прочие страницы такого документа, где есть слова шапки таблицы: их проверяет только учёт строк.
    #: У неразбираемого документа — страницы с таблицами, похожими на поставку: их проверяет человек.
    other_table_pages: list[int] = Field(default_factory=list)
    doc_type: DocType = DocType.UNKNOWN
    doc_type_reason: str = ""
    #: Раздел проектной документации: имя из :data:`tender.ingest.sections.SECTIONS`.
    section: str | None = None
    #: Раздел узнан по шифру, у которого бывает и другое значение.
    section_unclear: bool = False
    #: В документе ищутся только таблицы работ и машин, спецификаций в нём не нашлось.
    jobs_only: bool = False
    #: Человек уже решил, что это за файл и нужен ли он.
    checked: bool = False
    relevant: bool = False
    duplicate_of: str | None = None
    duplicate_reason: Literal["same_hash", "same_doc_other_format"] | None = None
    converted_from: str | None = None
    converted_to: str | None = None
    status: str = "ok"
    warnings: list[str] = Field(default_factory=list)


class Inventory(BaseModel):
    """Опись всего пакета тендера."""

    tender: str
    created_at: datetime
    documents: list[DocumentRecord] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    #: Версия правил классификации; 0 — опись, собранная до введения версий.
    rules_version: int = 0
    #: Исходники до распаковки и конвертации. У старых описей список неизвестен.
    raw_hashes: dict[str, str] | None = None


def sha256_file(path: Path) -> str:
    """SHA-256 содержимого ``path``, читаемого кусками по 1 МБ."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        while chunk := stream.read(_CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


def save_inventory(inv: Inventory, path: Path) -> None:
    """Записать ``inv`` в ``path`` как UTF-8 JSON; кириллица не экранируется."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(inv.model_dump_json(indent=2), encoding="utf-8")


def load_inventory(path: Path) -> Inventory:
    """Прочитать JSON из ``path`` и проверить его как :class:`Inventory`."""
    path = Path(path)
    if (path.parent / INGEST_PENDING).exists():
        raise ValueError("Обновление описи не завершено. Повторите проверку состава документов.")
    return Inventory.model_validate_json(path.read_text(encoding="utf-8"))


def copies_match(inv: Inventory, work: Path) -> bool:
    """Даже при неизменных исходниках опись и рабочие копии могли разойтись."""
    files = work / "files"
    try:
        if not files.is_dir() or (work / INGEST_PENDING).exists():
            return False
        root = files.resolve()
        for record in inv.documents:
            path = files / record.path
            if not path.resolve().is_relative_to(root) or sha256_file(path) != record.sha256:
                return False
    except OSError:
        return False
    return True
