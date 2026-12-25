"""Экран «Полный перечень»: отбор строк, поиск и место в документе."""

from __future__ import annotations

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

import tender.ui
from tender.assemble.pipeline import run_assemble
from tender.config import work_dir
from tender.extract.base import LeftRow, Leftovers
from tender.leftovers import LEFTOVERS_NAME
from tender.schema import Position, PositionList, SourceRef, save_positions
from tender.ui.full import COLUMNS


def _open(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, assembled: bool = True) -> AppTest:
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    raw = tmp_path / "tenders" / "t" / "raw"
    raw.mkdir(parents=True)
    (raw / "а.pdf").write_bytes(b"%PDF-1.4\n")
    folder = work_dir("t")
    folder.mkdir(parents=True)
    if assembled:
        read = [
            Position(name=name, quantity=2, unit="шт", sources=[SourceRef(file=file, page=1, table=1, row=row)])
            for name, file, row in [("Насос", "а.pdf", 1), ("Итого", "а.pdf", 2), ("Люк", "б.pdf", 1)]
        ]
        save_positions(folder / "positions.json", PositionList(tender="t", origin="pipeline", positions=read))
        left = Leftovers(rows=[LeftRow(text="Скоба | шт. | 4", reason="таблица не прочитана", file="б.pdf", page=2)])
        (folder / LEFTOVERS_NAME).write_text(left.model_dump_json(), encoding="utf-8")
        run_assemble("t")
    at = AppTest.from_file(Path(tender.ui.__file__).with_name("app.py"), default_timeout=30).run()
    at.button(key="screen-Полный перечень").click().run()
    assert not at.exception
    return at


def _names(at: AppTest) -> list[str]:
    return at.dataframe[0].value["Наименование"].tolist()


def test_all_rows_with_file_and_reason(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Видны все строки, у каждой файл, у отсеянной и неразобранной причина."""
    at = _open(tmp_path, monkeypatch)
    frame = at.dataframe[0].value
    assert list(frame.columns) == list(COLUMNS)
    assert _names(at) == ["Насос", "Итого", "Люк", "Скоба"]
    assert frame["Файл"].tolist() == ["а.pdf", "а.pdf", "б.pdf", "б.pdf"]
    assert frame["Почему"].tolist() == ["", "Итоговая строка", "", "Таблица не прочитана"]
    assert frame["Что со строкой"].tolist() == ["В перечне", "Отсеяна", "В перечне", "Не разобрана"]


def test_filters(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Поиск смотрит и на причину, файл отбирает свои строки, пустой отбор это говорит."""
    at = _open(tmp_path, monkeypatch)
    at.text_input(key="search-full-t").set_value("итоговая").run()
    assert _names(at) == ["Итого"]
    at.text_input(key="search-full-t").set_value("").run()
    at.selectbox(key="file-full-t").set_value("б.pdf").run()
    assert _names(at) == ["Люк", "Скоба"]
    at.text_input(key="search-full-t").set_value("такого нет").run()
    assert not at.dataframe and "Нет строк" in at.info[0].value


def test_open_document(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Кнопка есть у каждой строки, даже неразобранной: у всех известно место."""
    at = _open(tmp_path, monkeypatch)
    assert all("Открыть" in label for label in at.dataframe[0].value["Документ"])


def test_without_result(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Необработанный тендер: подсказка вместо таблицы."""
    at = _open(tmp_path, monkeypatch, assembled=False)
    assert "Перечня ещё нет" in at.info[0].value
