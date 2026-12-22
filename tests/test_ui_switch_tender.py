"""Проверка смены тендера на экранах «Отброшено и узлы» и «Опись»."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

import tender.ui
from tender.ingest.inventory import DocumentRecord, Inventory, save_inventory
from tender.jobs.queue import submit
from tender.schema import NodeDetail, Position, RejectedPosition


def _result(position: Position) -> dict[str, object]:
    """JSON собранного ``result.json`` с одной позицией."""
    return {
        "tender": "a",
        "origin": "pipeline",
        "positions": [position.model_dump(mode="json")],
    }


def _rejected(position: Position) -> list[dict[str, object]]:
    """JSON ``rejected.json`` с одной отброшенной позицией."""
    return [
        RejectedPosition(position=position, reason="работа").model_dump(mode="json")
    ]


def _write_json(path: Path, payload: object) -> None:
    """Записать JSON-файл, создав родительский каталог."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _make_tender(data_dir: Path, slug: str) -> None:
    """Создать каталог тендера и его рабочие файлы для теста."""
    (data_dir / "tenders" / slug / "raw").mkdir(parents=True)
    work = data_dir / "work" / slug
    _write_json(work / "result.json", _result(Position(name=f"позиция {slug}")))


def _open_screen(
    at: AppTest,
    slug: str,
    screen: str,
) -> AppTest:
    """Открыть экран Streamlit-приложения для выбранного тендера."""
    at.radio(key="screen").set_value(screen).run()
    assert not at.exception
    at.selectbox(key="slug").set_value(slug).run()
    assert not at.exception
    return at


def _rejected_key(at: AppTest) -> str:
    """Ключ таблицы отброшенных строк для текущего состояния приложения."""
    return f"rejected-{at.session_state.get('rejected-no', 0)}"


def test_switch_tender_clears_rejected_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Выбор строки в тендере ``a`` не применяется к тендеру ``b``."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    _make_tender(tmp_path, "a")
    _make_tender(tmp_path, "b")
    _write_json(
        tmp_path / "work" / "a" / "rejected.json",
        [
            item
            for index in range(5)
            for item in _rejected(Position(name=f"отброшено {index}"))
        ],
    )
    _write_json(
        tmp_path / "work" / "b" / "rejected.json",
        _rejected(Position(name="отброшено в b")),
    )

    at = AppTest.from_file(
        Path(tender.ui.__file__).with_name("app.py"), default_timeout=30
    ).run()
    assert not at.exception
    _open_screen(at, "a", "Отброшено и узлы")

    key = _rejected_key(at)
    at.session_state[key] = {"selection": {"rows": [4], "columns": [], "cells": []}}
    at.run()
    assert not at.exception
    assert at.button(key="restore")

    _open_screen(at, "b", "Отброшено и узлы")
    assert "restore" not in [button.key for button in at.button]


def test_node_count_is_formatted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Число узлов 8 показывается как «8», а не как «8.0»."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    _make_tender(tmp_path, "a")
    _write_json(
        tmp_path / "work" / "a" / "node_details.json",
        [
            NodeDetail(
                node="Рама",
                count=8,
                position=Position(name="Уголок"),
            ).model_dump(mode="json")
        ],
    )

    at = AppTest.from_file(
        Path(tender.ui.__file__).with_name("app.py"), default_timeout=30
    ).run()
    assert not at.exception
    _open_screen(at, "a", "Отброшено и узлы")

    assert "8" in at.dataframe[0].value.to_dict("records")[0]["Число узлов"]


def test_inventory_rerun_reports_duplicate_submit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Повторная обработка показывает ошибку вместо traceback."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    _make_tender(tmp_path, "a")
    save_inventory(
        Inventory(
            tender="a",
            created_at=datetime.now(),
            documents=[
                DocumentRecord(path="а.pdf", ext=".pdf", size=1, sha256="x")
            ],
        ),
        tmp_path / "work" / "a" / "inventory.json",
    )
    submit("a")

    at = AppTest.from_file(
        Path(tender.ui.__file__).with_name("app.py"), default_timeout=30
    ).run()
    assert not at.exception
    _open_screen(at, "a", "Опись")

    at.button(key="inventory-rerun").click().run()
    assert not at.exception
    assert "тендер a уже обрабатывается" in at.error[0].value
