"""Отмена всех ручных правок сразу и их возврат."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

import tender.ui
from tender.edits import AddedPosition, Edits, RowEdit, load_reset, open_edits, reset_edits, restore_reset, save_edits
from tender.schema import Position, PositionList, save_positions

_SLUG = "t1"


def _assemble(work: Path, *names: str) -> None:
    positions = [Position(name=name, quantity=1.0, unit="шт") for name in names]
    save_positions(work / "result.json", PositionList(tender=_SLUG, origin="pipeline", positions=positions))


def _delete(work: Path, index: int) -> Edits:
    """Удалить строку перечня и вернуть записанные правки."""
    positions, edits, _ = open_edits(work)
    edits.rows.append(RowEdit(index=index, before=positions[index], deleted=True))
    save_edits(work / "edits.json", edits)
    return open_edits(work)[1]


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Тендер из двух строк."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    raw = tmp_path / "tenders" / _SLUG / "raw"
    raw.mkdir(parents=True)
    (raw / "а.xlsx").write_bytes(b"x")
    folder = tmp_path / "work" / _SLUG
    folder.mkdir(parents=True)
    _assemble(folder, "Шкаф", "Балка")
    return folder


def test_reset_and_restore(work: Path) -> None:
    """После отмены правок нет, после возврата они те же вместе с журналом переноса."""
    saved = _delete(work, 0)
    lost = [{"index": 0, "before": {"name": "Лоток"}}]
    (work / "edits_lost.json").write_text(json.dumps(lost), encoding="utf-8")

    assert reset_edits(work) == 1
    assert open_edits(work)[1].count == 0
    assert not (work / "edits_lost.json").exists()

    assert restore_reset(work) == 1
    assert open_edits(work)[1].rows == saved.rows
    assert json.loads((work / "edits_lost.json").read_text(encoding="utf-8")) == lost
    assert load_reset(work) is None


def test_restore_swaps_with_new_edits(work: Path) -> None:
    """Правки, сделанные после отмены, при возврате прежних не пропадают."""
    old = _delete(work, 0)
    reset_edits(work)
    new = _delete(work, 1)
    restore_reset(work)
    assert open_edits(work)[1].rows == old.rows
    assert load_reset(work).edits.rows == new.rows


def test_reset_of_old_assembly(work: Path) -> None:
    """Правки к прежней сборке можно не переносить; вернув, их снова предлагают перенести."""
    _delete(work, 0)
    _assemble(work, "Шкаф", "Балка", "Насос")
    assert open_edits(work)[2]
    reset_edits(work)
    assert not open_edits(work)[2]
    restore_reset(work)
    assert open_edits(work)[2]


def test_second_reset_keeps_first_in_history(work: Path) -> None:
    """Отменённые раньше правки остаются хотя бы в истории файлов."""
    _delete(work, 0)
    reset_edits(work)
    first = (work / "edits_reset.json").read_bytes()
    _delete(work, 1)
    reset_edits(work)
    assert first in [path.read_bytes() for path in (work / ".a8").glob("*/edits_reset.json")]


def test_nothing_to_reset(work: Path) -> None:
    """Без правок отменять и возвращать нечего."""
    with pytest.raises(ValueError):
        reset_edits(work)
    with pytest.raises(ValueError):
        restore_reset(work)


def _open() -> AppTest:
    at = AppTest.from_file(Path(tender.ui.__file__).with_name("app.py"), default_timeout=30).run()
    at.button(key="screen-Перечень").click().run()
    assert not at.exception
    return at


def _keys(at: AppTest) -> list[str]:
    return [button.key for button in at.button]


def test_reset_asks_first(work: Path) -> None:
    """Кнопка на экране сначала спрашивает, потом отменяет всё, а возврат стоит рядом."""
    at = _open()
    assert "link-edits-reset" not in _keys(at)
    edits = open_edits(work)[1]
    edits.added.append(AddedPosition(name="Своя"))
    save_edits(work / "edits.json", edits)
    at.run()
    at.button(key="link-edits-reset").click().run()
    assert open_edits(work)[1].count == 1
    at.button(key="reset-yes").click().run()
    assert not at.exception
    assert open_edits(work)[1].count == 0
    assert at.dataframe[0].value["Наименование"].tolist() == ["Шкаф", "Балка"]

    at.button(key="link-edits-restore").click().run()
    at.button(key="reset-yes").click().run()
    assert not at.exception
    assert "Своя" in at.dataframe[0].value["Наименование"].tolist()


def test_start_without_old_edits(work: Path) -> None:
    """При правках к прежней сборке можно начать без них."""
    _delete(work, 0)
    _assemble(work, "Шкаф", "Балка", "Насос")
    at = _open()
    assert "transfer-edits" in _keys(at)
    at.button(key="edits-fresh").click().run()
    at.button(key="reset-yes").click().run()
    assert not at.exception
    assert "transfer-edits" not in _keys(at)
    assert not at.button(key="insert-end").disabled
