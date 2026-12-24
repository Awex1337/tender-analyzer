"""Вкладка «Состав узлов» экрана «Не вошло в перечень»."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

import tender.ui
from tender.schema import NodeDetail, Position


def _result(position: Position) -> dict[str, object]:
    """JSON собранного ``result.json`` с одной позицией."""
    return {
        "tender": "a",
        "origin": "pipeline",
        "positions": [position.model_dump(mode="json")],
    }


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
    at.button(key=f"screen-{screen}").click().run()
    assert not at.exception
    at.selectbox(key="slug").set_value(slug).run()
    assert not at.exception
    return at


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
    _open_screen(at, "a", "Не вошло в перечень")

    assert "8" in at.dataframe[0].value.to_dict("records")[0]["Число узлов"]
