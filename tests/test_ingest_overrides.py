"""Тесты ручных правок описи пакета тендера."""

from __future__ import annotations

import shutil
from datetime import datetime
from pathlib import Path

import pytest
from docx import Document

from ingest_helpers import make_pdf
from record_helpers import make_docx

from tender.ingest.classify import RULES_VERSION
from tender.ingest.inventory import (
    DocType,
    DocumentRecord,
    Inventory,
    load_inventory,
    save_inventory,
    sha256_file,
)
from tender.ingest.overrides import (
    DocOverride,
    apply_overrides,
    chosen_paths,
    load_overrides,
    save_overrides,
)
from tender.ingest.pipeline import build_inventory


def make_record(
    path: str = "а.docx",
    ext: str = ".docx",
    doc_type: DocType = DocType.UNKNOWN,
    **kwargs: object,
) -> DocumentRecord:
    """Запись описи с заданными полями; остальные поля — по умолчанию."""
    return DocumentRecord(
        path=path,
        ext=ext,
        size=1,
        sha256="x",
        doc_type=doc_type,
        **kwargs,  # type: ignore[arg-type]
    )


def make_inventory(*records: DocumentRecord) -> Inventory:
    """Опись из готовых записей."""
    return Inventory(tender="t", created_at=datetime.now(), documents=list(records))


def test_doc_type_override_makes_record_relevant() -> None:
    """Правка типа на релевантный делает запись релевантной."""
    record = make_record()
    inv = apply_overrides(make_inventory(record), {"а.docx": DocOverride(doc_type=DocType.TECH_PART)})

    assert inv.documents[0].doc_type == DocType.TECH_PART
    assert inv.documents[0].doc_type_reason == "исправлено вручную"
    assert inv.documents[0].relevant is True


def test_doc_type_override_to_estimate() -> None:
    """Документ, который человек назвал сметой, читается ради работ и машин."""
    record = make_record(doc_type=DocType.TECH_PART, relevant=True)
    inv = apply_overrides(make_inventory(record), {"а.docx": DocOverride(doc_type=DocType.ESTIMATE)})

    assert inv.documents[0].doc_type == DocType.ESTIMATE
    assert inv.documents[0].relevant and inv.documents[0].jobs_only


def test_doc_type_override_to_non_relevant_type() -> None:
    """Правка типа на неразбираемый снимает релевантность."""
    record = make_record(doc_type=DocType.TECH_PART, relevant=True)
    inv = apply_overrides(make_inventory(record), {"а.docx": DocOverride(doc_type=DocType.UNKNOWN)})

    assert inv.documents[0].relevant is False


def test_relevant_override_on_duplicate() -> None:
    """Ручная релевантность дубля делает его релевантным."""
    record = make_record(doc_type=DocType.TECH_PART, duplicate_of="б.docx")
    inv = apply_overrides(make_inventory(record), {"а.docx": DocOverride(relevant=True)})

    assert inv.documents[0].relevant is True


def test_type_override_on_duplicate_stays_not_relevant() -> None:
    """Правка только типа у дубля релевантность не возвращает."""
    record = make_record(doc_type=DocType.UNKNOWN, duplicate_of="б.docx")
    inv = apply_overrides(make_inventory(record), {"а.docx": DocOverride(doc_type=DocType.TECH_PART)})

    assert inv.documents[0].doc_type == DocType.TECH_PART
    assert inv.documents[0].relevant is False


def test_relevant_override_on_converted_source() -> None:
    """Ручная релевантность исходника конвертации не применяется."""
    record = make_record(ext=".doc", doc_type=DocType.TECH_PART, converted_to="а.docx")
    inv = apply_overrides(make_inventory(record), {"а.doc": DocOverride(relevant=True)})

    assert inv.documents[0].relevant is False


def test_relevant_override_on_not_converted_status() -> None:
    """Ручная релевантность записи со статусом ``not_converted`` не применяется."""
    record = make_record(doc_type=DocType.TECH_PART, status="not_converted")
    inv = apply_overrides(make_inventory(record), {"а.docx": DocOverride(relevant=True)})

    assert inv.documents[0].relevant is False


def test_unknown_path_gives_warning_and_source_unchanged() -> None:
    """Правка по несуществующему пути даёт предупреждение, исходник не меняется."""
    record = make_record()
    inv = make_inventory(record)
    result = apply_overrides(inv, {"нет.docx": DocOverride(doc_type=DocType.TECH_PART)})

    assert result.warnings == ["правка описи не применена, файла нет: нет.docx"]
    assert inv.warnings == []
    assert inv.documents[0].doc_type == DocType.UNKNOWN


def test_save_and_load_round_trip(tmp_path: Path) -> None:
    """Правки переживают запись и чтение файла."""
    path = tmp_path / "inventory.overrides.json"
    overrides = {"а.docx": DocOverride(doc_type=DocType.TECH_PART, relevant=True)}

    save_overrides(path, overrides)
    assert load_overrides(path) == overrides


def test_load_overrides_missing_file(tmp_path: Path) -> None:
    """Отсутствующий файл правок даёт пустой словарь."""
    assert load_overrides(tmp_path / "inventory.overrides.json") == {}


def test_build_inventory_applies_overrides(tmp_path: Path) -> None:
    """Правки применяются при сборке описи и переживают повторную сборку."""
    raw = tmp_path / "raw"
    raw.mkdir()
    document = Document()
    document.add_paragraph("Общие сведения")
    document.save(raw / "прочее.docx")

    work = tmp_path / "work"
    inv = build_inventory(raw, work, "t")
    assert inv.documents[0].doc_type != DocType.TECH_PART

    overrides_path = work / "inventory.overrides.json"
    save_overrides(overrides_path, {"прочее.docx": DocOverride(doc_type=DocType.TECH_PART)})

    inv = build_inventory(raw, work, "t")
    assert inv.documents[0].doc_type == DocType.TECH_PART
    assert inv.documents[0].relevant is True

    saved = load_inventory(work / "inventory.json")
    assert saved.documents[0].doc_type == DocType.TECH_PART
    assert saved.documents[0].relevant is True

    inv = build_inventory(raw, work, "t", keep=True)
    assert inv.documents[0].doc_type == DocType.TECH_PART
    assert inv.documents[0].relevant is True


def test_overrides_survive_new_rules(tmp_path: Path) -> None:
    """Опись старой версии правил пересобирается, а ручные типы остаются."""
    raw = tmp_path / "raw"
    raw.mkdir()
    for name in ("Паспорт насоса.docx", "ТЗ.docx"):
        document = Document()
        document.add_paragraph(name)
        document.save(raw / name)
    work = tmp_path / "work"
    inv = build_inventory(raw, work, "t")
    save_overrides(
        work / "inventory.overrides.json",
        {
            "Паспорт насоса.docx": DocOverride(doc_type=DocType.SPEC_DRAWING),
            "ТЗ.docx": DocOverride(relevant=False),
        },
    )
    inv.rules_version = RULES_VERSION - 1
    save_inventory(inv, work / "inventory.json")

    found = {r.path: r for r in build_inventory(raw, work, "t", keep=True).documents}

    assert found["Паспорт насоса.docx"].doc_type is DocType.SPEC_DRAWING
    assert found["Паспорт насоса.docx"].relevant is True
    assert found["ТЗ.docx"].relevant is False


def test_chosen_file_beats_its_copy(tmp_path: Path) -> None:
    """Файл, который велел читать человек, не уступает копии с понятным именем."""
    raw = tmp_path / "raw"
    raw.mkdir()
    document = Document()
    document.add_paragraph("Общие сведения")
    document.save(raw / "Приложение Б.docx")
    shutil.copyfile(raw / "Приложение Б.docx", raw / "ТЗ.docx")
    work = tmp_path / "work"
    save_overrides(
        work / "inventory.overrides.json",
        {"Приложение Б.docx": DocOverride(
            doc_type=DocType.SPEC_DRAWING, relevant=True, source_sha256=sha256_file(raw / "Приложение Б.docx")
        )},
    )

    found = {r.path: r for r in build_inventory(raw, work, "t").documents}

    assert found["Приложение Б.docx"].doc_type is DocType.SPEC_DRAWING
    assert found["Приложение Б.docx"].relevant is True
    assert found["ТЗ.docx"].duplicate_of == "Приложение Б.docx"
    assert found["ТЗ.docx"].relevant is False


@pytest.mark.parametrize(
    "override", [DocOverride(doc_type=DocType.TECH_PART), DocOverride(relevant=True)]
)
def test_unreadable_choice_keeps_readable_copy(tmp_path: Path, override: DocOverride) -> None:
    """Техническая часть в PDF не разбирается: выбор PDF не выключает её копию в Word."""
    raw = tmp_path / "raw"
    raw.mkdir()
    make_docx(raw / "Техническая часть.docx", "Общие сведения")
    make_pdf(raw / "Техническая часть.pdf", ["text"])
    work = tmp_path / "work"
    override.source_sha256 = sha256_file(raw / "Техническая часть.pdf")
    save_overrides(work / "inventory.overrides.json", {"Техническая часть.pdf": override})

    found = {r.path: r for r in build_inventory(raw, work, "t").documents}

    assert found["Техническая часть.docx"].relevant is True
    assert found["Техническая часть.docx"].duplicate_of is None
    assert found["Техническая часть.pdf"].duplicate_of == "Техническая часть.docx"


def test_chosen_paths() -> None:
    assert chosen_paths(
        {
            "а": DocOverride(doc_type=DocType.SPEC_DRAWING),
            "б": DocOverride(relevant=True),
            "в": DocOverride(doc_type=DocType.SPEC_DRAWING, relevant=False),
            "г": DocOverride(doc_type=DocType.ESTIMATE),
        }
    ) == {"а", "б"}


@pytest.mark.parametrize("doc_type", [DocType.TECH_PART, DocType.ESTIMATE])
def test_override_types_are_validated(doc_type: DocType) -> None:
    """Модель правки принимает типы из :class:`DocType`."""
    assert DocOverride(doc_type=doc_type).doc_type == doc_type
