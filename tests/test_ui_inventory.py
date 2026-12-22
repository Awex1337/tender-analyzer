"""Экран «Опись»: правка типов и участия сохраняется и держится при повторе."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from tender.ingest.inventory import (
    DocType,
    DocumentRecord,
    Inventory,
    load_inventory,
    save_inventory,
)
from tender.ingest.overrides import DocOverride, load_overrides
from tender.jobs.queue import latest_status
from tender.ui.inventory import changed_overrides

_SLUG = "t"


def make_inventory() -> Inventory:
    """Опись с одним разобранным файлом неизвестного типа."""
    return Inventory(
        tender="t",
        created_at=datetime.now(),
        documents=[
            DocumentRecord(
                path="а.pdf",
                ext=".pdf",
                size=1,
                sha256="x",
                doc_type=DocType.UNKNOWN,
            )
        ],
    )


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Каталог данных во временной папке."""
    folder = tmp_path / "data"
    folder.mkdir()
    monkeypatch.setenv("TENDER_DATA_DIR", str(folder))
    return folder


def make_tender(data_dir: Path, slug: str = _SLUG) -> None:
    """Каталог тендера с папкой ``raw``, чтобы приложение его видело."""
    (data_dir / "tenders" / slug / "raw").mkdir(parents=True)


def make_work(data_dir: Path, inv: Inventory, slug: str = _SLUG) -> Path:
    """Рабочий каталог тендера с описью; возвращает путь к нему."""
    wd = data_dir / "work" / slug
    wd.mkdir(parents=True)
    save_inventory(inv, wd / "inventory.json")
    return wd


def open_inventory(data_dir: Path, slug: str = _SLUG) -> AppTest:
    """Streamlit-приложение на экране «Опись» для тендера ``slug``."""
    import tender.ui

    at = AppTest.from_file(
        Path(tender.ui.__file__).with_name("app.py"), default_timeout=30
    ).run()
    assert not at.exception
    at.radio(key="screen").set_value("Опись").run()
    assert not at.exception
    at.selectbox(key="slug").set_value(slug).run()
    assert not at.exception
    return at


def test_changed_overrides_keeps_old_when_nothing_changed() -> None:
    """Без изменений правки остаются прежними."""
    inv = make_inventory()
    old = {"а.pdf": DocOverride(doc_type=DocType.VOR, relevant=True)}
    rows = [("а.pdf", inv.documents[0].doc_type, inv.documents[0].relevant)]
    assert changed_overrides(inv, rows, old) == old


def test_changed_overrides_records_new_type() -> None:
    """Смена типа даёт правку с новым типом."""
    inv = make_inventory()
    rows = [("а.pdf", DocType.SPEC_DRAWING, inv.documents[0].relevant)]
    result = changed_overrides(inv, rows, {})
    assert result["а.pdf"].doc_type == DocType.SPEC_DRAWING
    assert result["а.pdf"].relevant is None


def test_changed_overrides_records_new_relevance() -> None:
    """Смена участия даёт правку с новым признаком участия."""
    inv = make_inventory()
    rows = [("а.pdf", inv.documents[0].doc_type, True)]
    result = changed_overrides(inv, rows, {})
    assert result["а.pdf"].relevant is True
    assert result["а.pdf"].doc_type is None


def test_changed_overrides_keeps_other_field_of_old() -> None:
    """Правка типа не затирает прежнюю правку участия."""
    inv = make_inventory()
    old = {"а.pdf": DocOverride(relevant=True)}
    rows = [("а.pdf", DocType.VOR, True)]
    result = changed_overrides(inv, rows, old)
    assert result["а.pdf"].doc_type == DocType.VOR
    assert result["а.pdf"].relevant is True
    assert old == {"а.pdf": DocOverride(relevant=True)}


def test_edit_type_is_saved(data_dir: Path) -> None:
    """Правка типа в таблице попадает в файл правок и в опись."""
    make_tender(data_dir)
    make_work(data_dir, make_inventory())
    at = open_inventory(data_dir)

    at.session_state["inventory-0"] = {
        "edited_rows": {0: {"Тип": "Спецификация, чертёж"}},
        "added_rows": [],
        "deleted_rows": [],
    }
    at.run()
    assert not at.exception
    at.button(key="inventory-save").click().run()
    assert not at.exception

    wd = data_dir / "work" / _SLUG
    overrides = load_overrides(wd / "inventory.overrides.json")
    assert overrides["а.pdf"].doc_type == DocType.SPEC_DRAWING

    saved = load_inventory(wd / "inventory.json")
    assert saved.documents[0].doc_type == DocType.SPEC_DRAWING
    assert saved.documents[0].relevant is True


def test_unsupported_type_warns(data_dir: Path) -> None:
    """Тип, который программа не разбирает, даёт предупреждение."""
    make_tender(data_dir)
    make_work(data_dir, make_inventory())
    at = open_inventory(data_dir)

    at.session_state["inventory-0"] = {
        "edited_rows": {0: {"Тип": "Техническая часть, ТЗ", "Участвует": True}},
        "added_rows": [],
        "deleted_rows": [],
    }
    at.run()
    assert not at.exception
    assert any("программа не разбирает" in str(warning.value) for warning in at.warning)


def test_rerun_submits_job(data_dir: Path) -> None:
    """Кнопка «Сохранить и обработать заново» ставит задачу в очередь."""
    make_tender(data_dir)
    make_work(data_dir, make_inventory())
    at = open_inventory(data_dir)

    at.button(key="inventory-rerun").click().run()
    assert not at.exception

    status = latest_status(_SLUG)
    assert status is not None
    assert status.slug == _SLUG


def test_no_inventory_shows_hint(data_dir: Path) -> None:
    """Без файла описи экран сообщает, что описи ещё нет."""
    make_tender(data_dir)
    at = open_inventory(data_dir)
    assert any("Описи ещё нет" in str(info.value) for info in at.info)
</file>
