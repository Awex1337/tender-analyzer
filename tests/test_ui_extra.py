"""Тесты экрана «Не вошло в перечень»: таблицы, возврат строк и обработка ошибок."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

import tender
import tender.edits as edits_mod
import tender.ui.extra as extra_mod
from tender.edits import DELETED_REASON, open_edits, save_edits, set_row
from tender.edited_export import STALE_TEXT
from tender.schema import NodeDetail, Position, RejectedPosition, SourceRef

# Скрипт Streamlit лежит рядом с пакетом ``tender.ui``.
_APP_FILE = Path(tender.ui.__file__).with_name("app.py")

_SLUG = "test-extra"
_SCREEN = "Не вошло в перечень"
_NO_RESULT_INFO = "Перечня ещё нет: сначала обработайте тендер."
_ALREADY_RESTORED = "строка уже возвращена в перечень"


def _position(name: str, quantity: float | None = 1.0, unit: str | None = "шт") -> Position:
    """Простая позиция с одним источником для таблиц экрана."""
    return Position(
        name=name,
        quantity=quantity,
        unit=unit,
        sources=[SourceRef(file="doc.pdf", sheet="Лист 1", page=1, row=2)],
    )


def _dump(items: list) -> str:
    """JSON-список в том же виде, в котором его пишут результаты сборки."""
    return json.dumps([item.model_dump(mode="json") for item in items], ensure_ascii=False)


def _write(path: Path, payload: str) -> None:
    """Записать текст в файл, создав родительский каталог."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(payload, encoding="utf-8")


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Каталог данных приложения во временном каталоге теста."""
    target = tmp_path / "data"
    target.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("TENDER_DATA_DIR", str(target))
    return target


def _make_tender(data_dir: Path, slug: str = _SLUG) -> Path:
    """Каталог тендера с папкой ``raw`` и пустым рабочим каталогом."""
    raw = data_dir / "tenders" / slug / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    (data_dir / "work" / slug).mkdir(parents=True, exist_ok=True)
    return data_dir / "work" / slug


def _write_result(work: Path, positions: list[Position], slug: str = _SLUG) -> None:
    """``result.json`` с позициями: без него экран показывает подсказку."""
    payload = {
        "tender": slug,
        "origin": "pipeline",
        "positions": [position.model_dump(mode="json") for position in positions],
    }
    _write(work / "result.json", json.dumps(payload, ensure_ascii=False))


def _fill_lists(work: Path) -> None:
    """Заполнить все пять списков экрана: отброшенные, узлы, работы, машины, демонтаж."""
    rejected = [
        RejectedPosition(position=_position("Отброшенный кабель"), reason="дубликат"),
    ]
    details = [
        NodeDetail(node="Узел 1", count=2.0, position=_position("Балка Б1", quantity=12.5)),
    ]
    works = [
        {
            "name": "Монтаж конструкций",
            "unit": "т",
            "quantity": 3.25,
            "file": "vor.xlsx",
            "sheet": "Лист 2",
            "section": "Раздел 1",
            "row": 4,
        }
    ]
    machines = [
        {
            "name": "Автокран",
            "mark": "KS-5571",
            "quantity": 2.0,
            "purpose": "подъём конструкций",
            "file": "vor.xlsx",
            "table": 1,
            "row": 7,
        }
    ]
    dismantled = [_position("Демонтируемый щит", quantity=None, unit=None)]

    _write(work / "rejected.json", _dump(rejected))
    _write(work / "node_details.json", _dump(details))
    _write(work / "works.json", json.dumps(works, ensure_ascii=False))
    _write(work / "machines.json", json.dumps(machines, ensure_ascii=False))
    _write(work / "dismantled.json", _dump(dismantled))


def _open_screen(data_dir: Path, slug: str | None = _SLUG) -> AppTest:
    """Запустить приложение и переключиться на экран «Не вошло в перечень»."""
    at = AppTest.from_file(_APP_FILE, default_timeout=30).run()
    assert not at.exception
    at.button(key=f"screen-{_SCREEN}").click().run()
    assert not at.exception
    if slug is not None:
        at.selectbox(key="slug").set_value(slug).run()
        assert not at.exception
    return at


def _tab_texts(at: AppTest) -> list[str]:
    """Тексты всех вкладок экрана."""
    return [tab.label for tab in at.tabs]


def test_all_tabs_render_with_filled_lists(data_dir: Path) -> None:
    """Все пять вкладок рисуются, когда каждый список заполнен."""
    work = _make_tender(data_dir)
    _write_result(work, [_position("Кабель ВВГ")])
    _fill_lists(work)

    at = _open_screen(data_dir)

    assert _tab_texts(at) == ["Отброшено", "Состав узлов", "Работы", "Машины", "Демонтаж"]
    assert not at.exception


def test_all_tabs_render_without_lists(data_dir: Path) -> None:
    """Все вкладки рисуются и показывают подсказки, когда списков нет."""
    work = _make_tender(data_dir)
    _write_result(work, [_position("Кабель ВВГ")])

    at = _open_screen(data_dir)

    assert _tab_texts(at) == ["Отброшено", "Состав узлов", "Работы", "Машины", "Демонтаж"]
    assert not at.exception
    assert "Отброшенных строк нет." in [info.value for info in at.info]
    assert "Узлов нет." in [info.value for info in at.info]
    assert "Работ нет." in [info.value for info in at.info]
    assert "Машин нет." in [info.value for info in at.info]
    assert "Демонтажа нет." in [info.value for info in at.info]


def test_no_slug_shows_hint(data_dir: Path) -> None:
    """Без выбранного тендера экран показывает подсказку об отсутствии перечня."""
    _make_tender(data_dir)

    at = _open_screen(data_dir, slug=None)

    assert not at.exception
    assert _NO_RESULT_INFO in [info.value for info in at.info]


def test_missing_result_shows_hint(data_dir: Path) -> None:
    """Тендер без ``result.json`` показывает подсказку об отсутствии перечня."""
    _make_tender(data_dir)

    at = _open_screen(data_dir)

    assert not at.exception
    assert _NO_RESULT_INFO in [info.value for info in at.info]


def test_deleted_row_appears_in_rejected_table(data_dir: Path) -> None:
    """Строка, удалённая правкой, попадает в таблицу «Отброшено» с причиной."""
    work = _make_tender(data_dir)
    positions = [_position("Кабель ВВГ"), _position("Лоток ЛПМ")]
    _write_result(work, positions)

    edits = edits_mod.Edits(base=edits_mod.result_version(work / "result.json"))
    edits = set_row(edits, 0, positions[0], deleted=True)
    save_edits(work / "edits.json", edits)

    rows = extra_mod.rejected_rows(work)
    assert len(rows) == 1
    kind, number, item = rows[0]
    assert kind == "edit"
    assert number == 0
    assert item == RejectedPosition(position=positions[0], reason=DELETED_REASON)

    at = _open_screen(data_dir)
    assert not at.exception
    table = at.dataframe[0].value
    assert list(table.columns) == ["Наименование", "Ед.", "Кол-во", "Причина", "Источник"]
    assert DELETED_REASON in table.iloc[0].tolist()


def test_restore_file_row_appends_position(data_dir: Path) -> None:
    """Возврат строки из ``rejected.json`` добавляет копию позиции в ``edits.added``."""
    work = _make_tender(data_dir)
    _write_result(work, [_position("Кабель ВВГ")])
    position = _position("Отброшенный кабель", quantity=7.0)
    _write(work / "rejected.json", _dump([RejectedPosition(position=position, reason="дубликат")]))

    at = _open_screen(data_dir)
    at.session_state["rejected-0"] = {"selection": {"rows": [0], "columns": [], "cells": []}}
    at.run()
    assert not at.exception
    at.button(key="restore").click().run()
    assert not at.exception

    saved = json.loads((work / "edits.json").read_text(encoding="utf-8"))
    assert saved["added"] == [position.model_dump(mode="json")]


def test_restore_twice_reports_already_restored(data_dir: Path) -> None:
    """Повторный возврат той же строки показывает ошибку, а не падает."""
    work = _make_tender(data_dir)
    _write_result(work, [_position("Кабель ВВГ")])
    position = _position("Отброшенный кабель")
    _write(work / "rejected.json", _dump([RejectedPosition(position=position, reason="дубликат")]))

    at = _open_screen(data_dir)
    at.session_state["rejected-0"] = {"selection": {"rows": [0], "columns": [], "cells": []}}
    at.run()
    assert not at.exception
    at.button(key="restore").click().run()
    assert not at.exception

    # После возврата счётчик строк увеличен: выбор нужно снять заново.
    at.session_state["rejected-1"] = {"selection": {"rows": [0], "columns": [], "cells": []}}
    at.run()
    assert not at.exception
    at.button(key="restore").click().run()

    assert not at.exception
    assert _ALREADY_RESTORED in [error.value for error in at.error]


def test_restore_deleted_row_clears_flag(data_dir: Path) -> None:
    """Возврат удалённой строки снимает признак удаления в ``edits.json``."""
    work = _make_tender(data_dir)
    positions = [_position("Кабель ВВГ"), _position("Лоток ЛПМ")]
    _write_result(work, positions)

    edits = edits_mod.Edits(base=edits_mod.result_version(work / "result.json"))
    edits = set_row(edits, 1, positions[1], deleted=True)
    save_edits(work / "edits.json", edits)

    at = _open_screen(data_dir)
    at.session_state["rejected-0"] = {"selection": {"rows": [0], "columns": [], "cells": []}}
    at.run()
    assert not at.exception
    at.button(key="restore").click().run()
    assert not at.exception

    _, saved, stale = open_edits(work)
    assert not stale
    assert [row.index for row in saved.rows if row.deleted] == []
    assert extra_mod.rejected_rows(work) == []


def test_restore_with_stale_edits_sets_error(data_dir: Path) -> None:
    """Возврат при устаревших правках показывает ошибку ``STALE_TEXT``."""
    work = _make_tender(data_dir)
    positions = [_position("Кабель ВВГ")]
    _write_result(work, positions)
    _write(work / "rejected.json", _dump([RejectedPosition(position=positions[0], reason="дубликат")]))

    save_edits(work / "edits.json", edits_mod.Edits(base=edits_mod.result_version(work / "result.json")))
    # Пересборка перечня устаривает сохранённые правки.
    _write_result(work, [_position("Кабель ВВГ", quantity=2.0)])

    at = _open_screen(data_dir)
    at.session_state["rejected-0"] = {"selection": {"rows": [0], "columns": [], "cells": []}}
    at.run()
    assert not at.exception
    at.button(key="restore").click().run()

    assert not at.exception
    assert STALE_TEXT in [error.value for error in at.error]


def test_quantity_formatting(data_dir: Path) -> None:
    """Количества выводятся строками, отсутствующее количество — пустой строкой."""
    work = _make_tender(data_dir)
    _write_result(work, [_position("Кабель ВВГ")])
    _fill_lists(work)

    assert extra_mod._position_rows([_position("Щит", quantity=12.5)])[0][2] == "12,5"
    assert extra_mod._position_rows([_position("Щит", quantity=None, unit=None)])[0][2] == ""
    assert extra_mod._rejected_table(
        [("file", 0, RejectedPosition(position=_position("Кабель", quantity=None), reason="дубликат"))]
    )[0][2] == ""
    assert extra_mod._node_table(
        [NodeDetail(node="Узел 1", count=2.0, position=_position("Балка", quantity=None))]
    )[0][4] == ""
    assert extra_mod._work_table(
        [type("W", (), {"name": "Монтаж", "unit": None, "quantity": None, "section": None, "file": None})()]
    )[0][2] == ""
    assert extra_mod._machine_table(
        [type("M", (), {"name": "Кран", "mark": None, "quantity": None, "purpose": None, "file": None})()]
    )[0][2] == ""

    at = _open_screen(data_dir)
    assert not at.exception
    assert at.dataframe[0].value.iloc[0].tolist()[2] == "1"
