"""Версия правил классификации в описи пакета тендера."""

from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from tender.cli import main
from tender.ingest.classify import RULES_VERSION
from tender.ingest.inventory import DocumentRecord, Inventory, load_inventory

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
    assert RULES_VERSION == 11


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
