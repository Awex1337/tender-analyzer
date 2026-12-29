"""Версия правил классификации в описи пакета тендера."""

from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from tender.bench import _ensure_inventory
from tender.cli import main
from tender.ingest.classify import RULES_VERSION
from tender.ingest.inventory import DocType, DocumentRecord, Inventory, load_inventory, save_inventory
from tender.ingest.overrides import OVERRIDES_NAME, DocOverride, load_overrides, save_overrides
from tender.ingest.pipeline import build_inventory

# Опись, записанная до введения поля ``rules_version``.
_OLD_INVENTORY_JSON = """{
  "tender": "старый",
  "created_at": "2024-01-01T00:00:00",
  "documents": [],
  "warnings": []
}
"""


def _inventory(rules_version: int) -> Inventory:
    """Опись с одной записью документа и указанной версией правил."""
    return Inventory(
        tender="старый",
        created_at=datetime(2024, 1, 1),
        documents=[DocumentRecord(path="1.pdf", ext=".pdf", size=1, sha256="abc")],
        rules_version=rules_version,
    )


def test_old_inventory_json_loads_with_zero_version(tmp_path: Path) -> None:
    """JSON без поля ``rules_version`` читается, версия по умолчанию — 0."""
    path = tmp_path / "inventory.json"
    path.write_text(_OLD_INVENTORY_JSON, encoding="utf-8")

    inv = load_inventory(path)

    assert inv.rules_version == 0


def test_new_inventory_has_current_rules_version(tmp_path: Path) -> None:
    """Сохранённая и прочитанная опись содержит текущую версию правил."""
    path = tmp_path / "inventory.json"
    inv = _inventory(RULES_VERSION)
    path.write_text(inv.model_dump_json(indent=2), encoding="utf-8")

    assert load_inventory(path).rules_version == RULES_VERSION
    assert RULES_VERSION == 18


def test_extract_warns_about_stale_inventory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Разбор продолжает работу, но печатает предупреждение о старой описи."""
    wd = tmp_path / "work" / "старый"
    wd.mkdir(parents=True)
    (wd / "inventory.json").write_text(_OLD_INVENTORY_JSON, encoding="utf-8")

    def fake_work_dir(slug: str) -> Path:
        return tmp_path / "work" / slug

    def fake_run_extract(slug: str, llm: Any, only: str | None = None, ocr: Any = None) -> Any:
        return argparse.Namespace(
            report=[],
            works=0,
            machines=0,
            hard_cells=0,
            unparsed=0,
            llm_calls=0,
            ocr_pages=0,
            dismantled=0,
            dropped=0,
            left=0,
            duration_s=0.0,
            saved=[],
            warnings=[],
        )

    monkeypatch.setattr("tender.cli.work_dir", fake_work_dir)
    monkeypatch.setattr("tender.cli.run_extract", fake_run_extract)

    assert main(["extract", "--tender", "старый", "--no-llm", "--no-ocr"]) == 0

    out = capsys.readouterr().out
    assert (
        "Предупреждение: опись собрана старыми правилами, "
        "выполните tender ingest --tender старый"
    ) in out


@pytest.fixture
def package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    raw = tmp_path / "tenders" / "demo" / "raw"
    raw.mkdir(parents=True)
    (raw / "a.txt").write_bytes(b"abc")
    (raw / "b.txt").write_bytes(b"xyz")
    work = tmp_path / "work" / "demo"
    work.mkdir(parents=True)
    return raw, work


@pytest.mark.parametrize("version", [None, 15, 16, 17, 18])
def test_keep_upgrades_once(package, version) -> None:
    raw, work = package
    path = work / "inventory.json"
    old = _inventory(version or 0)
    old.tender = "demo"
    path.write_text(old.model_dump_json(exclude_none=True, exclude={"rules_version"} if version is None else set()))
    assert main(["ingest", "--tender", "demo", "--keep"]) == 0
    inv = load_inventory(path)
    assert inv.rules_version == RULES_VERSION
    assert set(inv.raw_hashes) == {"a.txt", "b.txt"}
    assert main(["ingest", "--tender", "demo", "--keep"]) == 0
    assert load_inventory(path) == inv
    assert main(["ingest", "--tender", "demo"]) == 0
    assert load_inventory(path).created_at > inv.created_at


def test_bench_detects_add_remove_and_same_size_replacement(package) -> None:
    raw, work = package
    path = work / "inventory.json"
    _ensure_inventory("demo")
    first = load_inventory(path)
    _ensure_inventory("demo")
    assert load_inventory(path) == first
    (raw / "a.txt").write_bytes(b"def")
    _ensure_inventory("demo")
    assert load_inventory(path).raw_hashes != first.raw_hashes
    (raw / "b.txt").rename(raw / "c.txt")
    _ensure_inventory("demo")
    assert {r.path for r in load_inventory(path).documents} == {"a.txt", "c.txt"}


def test_missing_raw_keeps_results_and_rejects_bench(package, capsys) -> None:
    raw, work = package
    build_inventory(raw, work, "demo")
    for name in ["result.json", "edits.json", OVERRIDES_NAME]:
        (work / name).write_text("{}")
    before = {p: p.read_bytes() for p in work.rglob("*") if p.is_file()}
    raw.rename(raw.with_name("absent"))
    assert main(["ingest", "--tender", "demo", "--keep"]) == 0
    assert "Не удалось подтвердить актуальность" in capsys.readouterr().out
    with pytest.raises(FileNotFoundError, match="актуальность"):
        _ensure_inventory("demo")
    assert all(p.read_bytes() == content for p, content in before.items())


def test_failed_rebuild_keeps_files_and_inventory(package, monkeypatch) -> None:
    raw, work = package
    first = build_inventory(raw, work, "demo")
    (raw / "a.txt").write_bytes(b"def")

    def fail(*args):
        raise OSError("ошибка записи")

    monkeypatch.setattr("tender.ingest.pipeline.save_inventory", fail)
    with pytest.raises(OSError, match="ошибка записи"):
        build_inventory(raw, work, "demo", keep=True)
    assert load_inventory(work / "inventory.json") == first
    assert (work / "files" / "a.txt").read_bytes() == b"abc"


@pytest.mark.parametrize("missing_first", [False, True])
def test_choices_follow_original_only(package, missing_first) -> None:
    raw, work = package
    first = build_inventory(raw, work, "demo")
    first.rules_version = 15
    save_inventory(first, work / "inventory.json")
    choices = work / OVERRIDES_NAME
    save_overrides(choices, {"a.txt": DocOverride(doc_type=DocType.VOR, relevant=True),
                             "b.txt": DocOverride(relevant=False)})
    for name in ["result.json", "edits.json"]:
        (work / name).write_text("original")
    source = raw / "a.txt"
    if missing_first:
        source.unlink()
        inv = build_inventory(raw, work, "demo", keep=True)
        assert any("файла нет" in w for w in inv.warnings)
    source.write_bytes(b"def")
    for _ in range(2):
        inv = build_inventory(raw, work, "demo")
        a, b = inv.documents
        assert not a.checked and a.doc_type != DocType.VOR
        assert b.checked and not b.relevant
        assert any("содержимое изменилось" in w for w in inv.warnings)
        assert load_overrides(choices)["a.txt"].doc_type == DocType.VOR
    source.write_bytes(b"abc")
    a = build_inventory(raw, work, "demo", keep=True).documents[0]
    assert a.relevant and a.doc_type == DocType.VOR
    for name in ["result.json", "edits.json"]:
        assert (work / name).read_text() == "original"


def test_unknown_legacy_choice_needs_confirmation(package) -> None:
    raw, work = package
    (work / OVERRIDES_NAME).write_text('{"a.txt":{"relevant":true}}')
    for _ in range(2):
        inv = build_inventory(raw, work, "demo")
        assert not inv.documents[0].checked
        assert any("не удалось подтвердить исходный файл" in w for w in inv.warnings)


def test_legacy_choice_survives_remove_and_restore(package) -> None:
    from tender.tender_files import remove_document, restore_document

    raw, work = package
    build_inventory(raw, work, "demo")
    (work / OVERRIDES_NAME).write_text('{"a.txt":{"relevant":true}}')
    removed = remove_document("demo", "a.txt")
    build_inventory(raw, work, "demo")
    restore_document("demo", removed)
    assert build_inventory(raw, work, "demo").documents[0].relevant


def test_new_tick_does_not_inherit_replaced_type(package) -> None:
    from tender.ui.documents import set_relevant, set_type

    raw, work = package
    build_inventory(raw, work, "demo")
    set_type("demo", "a.txt", DocType.VOR)
    (raw / "a.txt").write_bytes(b"123")
    build_inventory(raw, work, "demo")
    set_relevant("demo", "a.txt", True)
    inv = build_inventory(raw, work, "demo")
    assert inv.documents[0].relevant and inv.documents[0].doc_type != DocType.VOR
    assert not any("правка описи" in w for w in inv.warnings)


def test_unreadable_source_is_not_a_removed_file(package, monkeypatch) -> None:
    raw, work = package
    first = build_inventory(raw, work, "demo")

    def denied(path):
        raise PermissionError("нет доступа")

    monkeypatch.setattr("tender.ingest.pipeline.sha256_file", denied)
    with pytest.raises(FileNotFoundError, match="актуальность"):
        _ensure_inventory("demo")
    assert load_inventory(work / "inventory.json") == first


@pytest.mark.parametrize("action", ["neighbor", "restore", "null"])
def test_no_hash_is_not_explicit_consent(package, action):
    from tender.tender_files import remove_document, restore_document

    raw, work = package
    path = work / OVERRIDES_NAME
    path.write_text('{"a.txt":{"relevant":false}}')
    if action == "neighbor":
        choices = load_overrides(path)
        choices["b.txt"] = DocOverride(relevant=True)
        save_overrides(path, choices)
    elif action == "restore":
        restore_document("demo", remove_document("demo", "a.txt"))
    else:
        path.write_text('{"a.txt":{"relevant":false,"source_sha256":null}}')
    (raw / "a.txt").write_bytes(b"def")
    inv = build_inventory(raw, work, "demo")
    assert not inv.documents[0].checked
    assert any("не удалось подтвердить" in w and "a.txt" in w for w in inv.warnings)
    assert load_overrides(path)["a.txt"].relevant is False
