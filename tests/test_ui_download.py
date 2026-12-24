"""Скачивание книги перечня и перенос правок после пересборки."""

from __future__ import annotations

import io
import json
from pathlib import Path

import openpyxl
import pytest
import tender.ui
from streamlit.testing.v1 import AppTest

from tender.edits import Edits, RowEdit, open_edits, save_edits
from tender.schema import Position, PositionList, save_positions

_SLUG = "t1"
_SCREEN = "Перечень"
_LOST_NAME = "Балка"


def _result(positions: list[Position]) -> PositionList:
    """Список позиций для ``result.json``."""
    return PositionList(tender=_SLUG, origin="pipeline", positions=positions)


def _write_result(wd: Path, positions: list[Position]) -> None:
    """Записать ``result.json`` каталога работы."""
    save_positions(wd / "result.json", _result(positions))


def _make_tender(data_dir: Path, slug: str = _SLUG) -> Path:
    """Каталог тендера с одним исходным документом и перечнем из двух строк."""
    raw = data_dir / "tenders" / slug / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    (raw / "vor.xlsx").write_bytes(b"x")
    wd = data_dir / "work" / slug
    wd.mkdir(parents=True, exist_ok=True)
    _write_result(
        wd,
        [
            Position(name="Шкаф", quantity=1.0, unit="шт"),
            Position(name=_LOST_NAME, quantity=2.0, unit="шт"),
        ],
    )
    return wd


def _app(data_dir: Path) -> AppTest:
    """Запустить приложение и открыть экран «Перечень»."""
    at = AppTest.from_file(
        Path(tender.ui.__file__).with_name("app.py"), default_timeout=30
    ).run()
    assert not at.exception
    at.button(key=f"screen-{_SCREEN}").click().run()
    assert not at.exception
    at.selectbox(key="slug").set_value(_SLUG).run()
    assert not at.exception
    return at


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Каталог данных во временной папке."""
    root = tmp_path / "data"
    monkeypatch.setenv("TENDER_DATA_DIR", str(root))
    return root


def test_prepare_then_download(data_dir: Path) -> None:
    """Кнопка готовит книгу, и её байты открываются как xlsx."""
    wd = _make_tender(data_dir)
    at = _app(data_dir)

    at.button(key="prepare-xlsx").click().run()
    assert not at.exception
    assert len(at.download_button) == 1

    signature, payload = at.session_state["xlsx"]
    assert signature[0] == _SLUG
    book = openpyxl.load_workbook(io.BytesIO(payload))
    assert "Мат" in book.sheetnames

    # Правка появляется после любой новой записи: книга устаревает и кнопка исчезает.
    positions, edits, stale = open_edits(wd)
    assert stale is False
    save_edits(
        wd / "edits.json",
        Edits(base=edits.base, added=[Position(name="Доска", quantity=3.0)]),
    )
    at.run()
    assert not at.exception
    assert len(at.download_button) == 0


def test_stale_shows_transfer(data_dir: Path) -> None:
    """Устаревшие правки: кнопка переноса есть, подготовки книги нет."""
    wd = _make_tender(data_dir)
    positions, _, _ = open_edits(wd)
    save_edits(
        wd / "edits.json",
        Edits(
            base="старая-сборка",
            rows=[
                RowEdit(
                    index=0,
                    before=positions[0],
                    after=positions[0].model_copy(update={"name": "Шкаф новый"}),
                ),
                RowEdit(index=1, before=positions[1], deleted=True),
            ],
        ),
    )
    _write_result(wd, [positions[0]])

    at = _app(data_dir)
    assert at.button(key="transfer-edits") is not None
    assert "prepare-xlsx" not in [button.key for button in at.button]

    at.button(key="transfer-edits").click().run()
    assert not at.exception

    _, _, stale = open_edits(wd)
    assert stale is False
    assert any(_LOST_NAME in element.value for element in at.warning)
    assert (wd / "edits_lost.json").is_file()
    assert json.loads((wd / "edits_lost.json").read_text(encoding="utf-8"))
    reopened = _app(data_dir)
    assert any(_LOST_NAME in element.value for element in reopened.warning)
