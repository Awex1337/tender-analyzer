"""Экран «Перечень»: правка, проверка, удаление и добавление строк.

Все данные создаются в ``tmp_path``: каталог тендера с ``raw`` и ``result.json``
из трёх позиций. Правки проверяются в ``edits.json``, ``result.json`` не меняется.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

import tender.ui
from tender.edits import AddedPosition, open_edits, save_edits

_SLUG = "t1"


def _result(positions: list[dict]) -> dict:
    """Собранный перечень ``result.json`` из упрощённых описаний позиций."""
    return {
        "tender": _SLUG,
        "origin": "pipeline",
        "positions": [
            {
                "name": name,
                "unit": unit,
                "quantity": quantity,
                "category": category,
                **extra,
            }
            for name, unit, quantity, category, extra in positions
        ],
    }


def _make_tender(data_dir: Path, positions: list[dict] | None = None) -> None:
    """Каталог тендера с исходными файлами и перечнем из трёх позиций."""
    raw = data_dir / "tenders" / _SLUG / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    (raw / "vor.pdf").write_bytes(b"%PDF-1.4\n")
    work = data_dir / "work" / _SLUG
    work.mkdir(parents=True, exist_ok=True)
    payload = _result(
        positions
        or [
            ("Балка", "т", 1.5, "material", {}),
            ("Насос", "шт", 2.0, "equipment", {}),
            ("Крепёж", "шт", 40.0, "material", {}),
        ]
    )
    (work / "result.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Каталог данных в ``tmp_path``, указанный через ``TENDER_DATA_DIR``."""
    target = tmp_path / "data"
    target.mkdir()
    monkeypatch.setenv("TENDER_DATA_DIR", str(target))
    return target


def open_positions(data_dir: Path, positions: list[dict] | None = None) -> AppTest:
    """Запустить приложение на экране «Перечень» с выбранным тендером."""
    _make_tender(data_dir, positions)
    at = AppTest.from_file(
        Path(tender.ui.__file__).with_name("app.py"), default_timeout=30
    ).run()
    assert not at.exception
    at.button(key="screen-Перечень").click().run()
    assert not at.exception
    at.selectbox(key="slug").set_value(_SLUG).run()
    assert not at.exception
    return at


def select_row(at: AppTest, number: int) -> AppTest:
    """Отметить строку таблицы с номером ``number`` и открыть её окно.

    Ключ виджета таблицы содержит номер таблицы, который меняется после каждой
    записанной правки, поэтому состояние выбора пишется в текущий ключ.
    """
    at.session_state[f"positions-{table_no(at)}"] = {
        "selection": {"rows": [number], "columns": [], "cells": []}
    }
    at.run()
    at.button(key="window-open").click().run()
    assert not at.exception
    return at


def edits_path(data_dir: Path) -> Path:
    """Путь к файлу правок тендера."""
    return data_dir / "work" / _SLUG / "edits.json"


def read_edits(data_dir: Path) -> dict:
    """Содержимое ``edits.json`` как словарь."""
    return json.loads(edits_path(data_dir).read_text(encoding="utf-8"))


def result_text(data_dir: Path) -> str:
    """Текст ``result.json`` для проверки, что он не изменился."""
    return (data_dir / "work" / _SLUG / "result.json").read_text(encoding="utf-8")


def table_no(at: AppTest) -> int:
    """Текущий номер таблицы: он меняется после каждой записанной правки.

    До первой правки ключ в ``session_state`` не создан, поэтому берётся
    значение по умолчанию, такое же как в ``tender.ui.positions``.
    """
    return int(at.session_state.get("table-no", 0))


def test_bad_quantity_reports_error_and_saves_nothing(data_dir: Path) -> None:
    """Неразобранное количество: сообщение об ошибке и никакого ``edits.json``."""
    at = select_row(open_positions(data_dir), 1)
    at.text_input(key="edit-quantity-0-1").set_value("12 шт").run()
    assert not at.exception
    at.button(key="edit-save-0-1").click().run()

    assert not at.exception
    assert any("Количество должно быть числом" in error.value for error in at.error)
    assert not edits_path(data_dir).exists()


def test_quantity_with_space_and_comma_is_saved(data_dir: Path) -> None:
    """«1 250,5» записывается как 1250.5, ``result.json`` остаётся прежним."""
    at = open_positions(data_dir)
    before = result_text(data_dir)
    at = select_row(at, 1)
    at.text_input(key="edit-quantity-0-1").set_value("1 250,5").run()
    assert not at.exception
    at.button(key="edit-save-0-1").click().run()

    assert not at.exception
    row = read_edits(data_dir)["rows"][0]
    assert row["index"] == 1
    assert row["after"]["quantity"] == 1250.5
    assert result_text(data_dir) == before


def test_check_marks_row(data_dir: Path) -> None:
    """Кнопка «Проверено» ставит галочку и снимает спорность позиции."""
    at = select_row(open_positions(data_dir), 1)
    at.button(key="edit-check-0-1").click().run()

    assert not at.exception
    row = read_edits(data_dir)["rows"][0]
    assert row["checked"] is True
    assert row["after"] is None


def test_delete_removes_row(data_dir: Path) -> None:
    """Кнопка «Удалить» помечает строку удалённой."""
    at = select_row(open_positions(data_dir), 1)
    at.button(key="danger-rows-delete").click().run()

    assert not at.exception
    row = read_edits(data_dir)["rows"][0]
    assert row["deleted"] is True


def test_reset_restores_original_row(data_dir: Path) -> None:
    """«Вернуть как было» убирает правку, галочку и удаление."""
    at = select_row(open_positions(data_dir), 0)
    at.text_input(key="edit-name-0-0").set_value("Балка новая").run()
    assert not at.exception
    at.button(key="edit-save-0-0").click().run()
    assert not at.exception
    assert read_edits(data_dir)["rows"][0]["after"]["name"] == "Балка новая"

    at = select_row(at, 0)
    at.button(key=f"edit-reset-{table_no(at)}-0").click().run()

    assert not at.exception
    if edits_path(data_dir).exists():
        assert all(
            not (item["after"] or item["checked"] or item["deleted"])
            for item in read_edits(data_dir)["rows"]
        )


def test_conflict_row_shows_warning(data_dir: Path) -> None:
    """Строка с расхождением количеств показывает предупреждение с источниками."""
    positions = [
        ("Балка", "т", 1.5, "material", {}),
        (
            "Насос",
            "шт",
            2.0,
            "equipment",
            {
                "qty_conflict": True,
                "quantity_by_source": {"vor.pdf": "2", "spec.docx": "3"},
            },
        ),
        ("Крепёж", "шт", 40.0, "material", {}),
    ]
    at = select_row(open_positions(data_dir, positions), 1)

    assert any("Количества в документах расходятся" in w.value for w in at.warning)


def test_checked_row_keeps_original_flags(data_dir: Path) -> None:
    """После проверки и правки в ``after`` остаются исходные флаги позиции."""
    positions = [
        ("Балка", "т", 1.5, "material", {}),
        ("Насос", "шт", 2.0, "equipment", {"flags": ["ocr"], "confidence": 0.4}),
        ("Крепёж", "шт", 40.0, "material", {}),
    ]
    at = select_row(open_positions(data_dir, positions), 1)
    at.button(key="edit-check-0-1").click().run()
    assert not at.exception
    at = select_row(at, 1)
    at.text_input(key=f"edit-name-{table_no(at)}-1").set_value("Насос центробежный").run()
    assert not at.exception
    at.button(key=f"edit-save-{table_no(at)}-1").click().run()

    assert not at.exception
    row = read_edits(data_dir)["rows"][0]
    assert row["after"]["name"] == "Насос центробежный"
    assert row["after"]["flags"] == ["ocr"]
    assert row["after"]["confidence"] == 0.4


def select_rows(at: AppTest, numbers: list[int]) -> AppTest:
    """Отметить несколько строк галочками."""
    at.session_state[f"positions-{table_no(at)}"] = {
        "selection": {"rows": numbers, "columns": [], "cells": []}
    }
    return at.run()


def names(at: AppTest) -> list[str]:
    """Наименования таблицы по порядку."""
    return at.dataframe[0].value["Наименование"].tolist()


def insert(at: AppTest, button: str, name: str) -> AppTest:
    """Открыть окно новой строки, заполнить и сохранить."""
    at.button(key=button).click().run()
    no = table_no(at)
    at.text_input(key=f"add-name-{no}").set_value(name)
    at.text_input(key=f"add-quantity-{no}").set_value("3")
    at.button(key="add-save").click().run()
    assert not at.exception
    return at


def test_insert_above_and_below(data_dir: Path) -> None:
    """Новая строка встаёт рядом с выбранной, а не в конец, и остаётся выбранной."""
    at = select_row(open_positions(data_dir), 1)
    insert(at, "insert-above", "Выше")
    assert names(at) == ["Балка", "Выше", "Насос", "Крепёж"]
    assert at.text_input(key=f"edit-name-{table_no(at)}-a0").value == "Выше"

    insert(select_row(at, 2), "insert-below", "Ниже")
    assert names(at) == ["Балка", "Выше", "Насос", "Ниже", "Крепёж"]

    # Рядом с добавленной строкой тоже можно вставить.
    insert(select_row(at, 1), "insert-below", "Между")
    assert names(at) == ["Балка", "Выше", "Между", "Насос", "Ниже", "Крепёж"]
    insert(select_row(at, 0), "insert-above", "Первая")
    assert names(at)[0] == "Первая"


def test_saved_row_is_open_without_tick(data_dir: Path) -> None:
    """После «Сохранить» окно той же строки открыто, галочки на ней нет: снимать нечего."""
    at = select_row(open_positions(data_dir), 1)
    at.button(key="edit-save-0-1").click().run()
    assert at.text_input(key="edit-name-1-1").value == "Насос"
    selection = json.loads(at.dataframe[0].proto.selection_default)["selection"]
    assert (selection["rows"], selection["cells"]) == ([], [])


def test_new_row_takes_category_of_neighbour(data_dir: Path) -> None:
    """Рядом с оборудованием вставляется оборудование, рядом с материалом — материал."""
    at = insert(select_row(open_positions(data_dir), 1), "insert-below", "Агрегат")
    insert(select_row(at, 0), "insert-above", "Лист")
    added = {item["name"]: item["category"] for item in read_edits(data_dir)["added"]}
    assert added == {"Агрегат": "equipment", "Лист": "material"}


def test_insert_without_name_reports_error(data_dir: Path) -> None:
    """Пустое наименование: ошибка в окне, ничего не записано."""
    at = open_positions(data_dir)
    at.button(key="insert-end").click().run()
    at.button(key="add-save").click().run()
    assert not at.exception
    assert any("Введите наименование" in error.value for error in at.error)
    assert not edits_path(data_dir).exists()


def test_edit_added_row_saves_new_name(data_dir: Path) -> None:
    """Добавленную строку можно править: «Сохранить» обновляет ``edits.added``."""
    at = insert(open_positions(data_dir), "insert-end", "Допор")
    assert names(at)[-1] == "Допор"
    at = select_row(at, 3)
    at.text_input(key=f"edit-name-{table_no(at)}-a0").set_value("Допор новый").run()
    at.button(key=f"edit-save-{table_no(at)}-a0").click().run()

    assert not at.exception
    assert read_edits(data_dir)["added"][0]["name"] == "Допор новый"


def test_delete_several_rows_and_undo(data_dir: Path) -> None:
    """Несколько строк, среди них добавленная, удаляются и возвращаются одним нажатием."""
    at = open_positions(data_dir)
    assert at.button(key="undo-last").disabled
    assert at.button(key="danger-rows-delete").disabled
    insert(select_row(at, 0), "insert-below", "Своя")
    select_rows(at, [0, 1, 3])
    at.button(key="danger-rows-delete").click().run()
    assert not at.exception
    assert names(at) == ["Насос"]

    at.button(key="undo-last").click().run()
    assert names(at) == ["Балка", "Своя", "Насос", "Крепёж"]
    at.button(key="undo-last").click().run()
    assert names(at) == ["Балка", "Насос", "Крепёж"]
    assert at.button(key="undo-last").disabled


def test_no_undo_after_foreign_change(data_dir: Path) -> None:
    """Если правки изменили в другой вкладке, отмена их не стирает."""
    at = select_row(open_positions(data_dir), 0)
    at.button(key="danger-rows-delete").click().run()
    other = open_edits(edits_path(data_dir).parent)[1]
    other.added.append(AddedPosition(name="Чужая"))
    save_edits(edits_path(data_dir), other)

    at.button(key="undo-last").click().run()
    assert not at.exception
    assert any("отменить уже нельзя" in error.value for error in at.error)
    assert [item["name"] for item in read_edits(data_dir)["added"]] == ["Чужая"]
    assert at.button(key="undo-last").disabled


def test_added_row_changed_elsewhere_is_not_touched(data_dir: Path) -> None:
    """В другой вкладке вставили строку, номера сдвинулись: удаляется не та — отказ."""
    at = insert(open_positions(data_dir), "insert-end", "Своя")
    other = open_edits(edits_path(data_dir).parent)[1]
    other.added.insert(0, AddedPosition(name="Чужая"))
    save_edits(edits_path(data_dir), other)
    at.button(key="danger-rows-delete").click().run()
    assert any("в другой вкладке" in error.value for error in at.error)
    assert not any(item["deleted"] for item in read_edits(data_dir)["added"])


def test_journal_is_written_by_itself(data_dir: Path) -> None:
    """Журнал правок обновляется после каждого действия, и после отмены тоже."""
    journal = data_dir / "work" / _SLUG / "feedback.jsonl"
    at = select_row(open_positions(data_dir), 0)
    at.button(key="danger-rows-delete").click().run()
    assert [json.loads(line)["action"] for line in journal.read_text("utf-8").splitlines()] == [
        "deleted"
    ]
    at.button(key="undo-last").click().run()
    assert journal.read_text("utf-8") == ""
