"""Не вошедшее в перечень на экране «Полный перечень»: причины, возврат строк и вкладки."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest
from streamlit.testing.v1.element_tree import Selectbox

import tender
import tender.edits as edits_mod
import tender.ui.extra as extra_mod
from tender.assemble import cleanup, nodes
from tender.ingest.inventory import DocumentRecord, Inventory, save_inventory
from tender.edits import (
    DELETED_REASON,
    AddedPosition,
    final_positions,
    open_edits,
    save_edits,
    set_row,
)
from tender.full_list import State
from tender.schema import NodeDetail, Position, RejectedPosition, SourceRef

# Скрипт Streamlit лежит рядом с пакетом ``tender.ui``.
_APP_FILE = Path(tender.ui.__file__).with_name("app.py")

_SLUG = "test-extra"
_SCREEN = "Полный перечень"
_NO_RESULT_INFO = "Перечня ещё нет: сначала обработайте тендер."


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
    """Заполнить списки экрана: отброшенные и узлы."""
    rejected = [
        RejectedPosition(position=_position("Отброшенный кабель"), reason="дубликат"),
    ]
    details = [
        NodeDetail(node="Узел 1", count=2.0, position=_position("Балка Б1", quantity=12.5)),
    ]

    _write(work / "rejected.json", _dump(rejected))
    _write(work / "node_details.json", _dump(details))


def _open_screen(data_dir: Path, slug: str | None = _SLUG) -> AppTest:
    """Запустить приложение и переключиться на экран «Полный перечень»."""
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
    """Все вкладки рисуются, когда каждый список заполнен."""
    work = _make_tender(data_dir)
    _write_result(work, [_position("Кабель ВВГ")])
    _fill_lists(work)

    at = _open_screen(data_dir)

    assert _tab_texts(at) == ["Все строки", "Не разобрано", "Состав узлов"]
    assert not at.exception


def test_all_tabs_render_without_lists(data_dir: Path) -> None:
    """Все вкладки рисуются и показывают подсказки, когда списков нет."""
    work = _make_tender(data_dir)
    _write_result(work, [_position("Кабель ВВГ")])

    at = _open_screen(data_dir)

    assert _tab_texts(at) == ["Все строки", "Не разобрано", "Состав узлов"]
    assert not at.exception
    assert "Узлов нет." in [info.value for info in at.info]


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


def _html(at: AppTest) -> str:
    """Разметка экрана одним текстом."""
    return " ".join(str(block.proto.body) for block in at.get("html"))


def _reject(work: Path, items: list[tuple[str, str]]) -> list[RejectedPosition]:
    """Записать отброшенные строки: наименование и причина."""
    rows = [RejectedPosition(position=_position(name), reason=reason) for name, reason in items]
    _write(work / "rejected.json", _dump(rows))
    return rows


def test_every_reason_has_explanation() -> None:
    """У каждой причины сборки есть группа с объяснением."""
    known = {reason for group in extra_mod.GROUPS for reason in group.reasons}
    reasons = {
        value for name, value in vars(cleanup).items() if name.startswith("_REASON_")
    } | set(cleanup._FOREIGN_REASONS.values()) | {nodes._HEADING_REASON}
    assert reasons <= known


def _dropped(at: AppTest) -> AppTest:
    """Оставить в таблице отсеянные строки."""
    at.button_group(key=f"full-state-{_SLUG}").set_value(State.DROPPED).run()
    assert not at.exception
    return at


def _reason(at: AppTest) -> Selectbox:
    return next(box for box in at.selectbox if box.key.startswith("full-reason-"))


def _names(at: AppTest) -> list[str]:
    return at.dataframe[0].value["Наименование"].tolist()


def _tick(at: AppTest, *names: str) -> AppTest:
    """Отметить строки галочками."""
    shown = _names(at)
    key = at.session_state["table-boxes"][0]
    rows = [shown.index(name) for name in names]
    at.session_state[key] = {"selection": {"rows": rows, "columns": [], "cells": []}}
    at.run()
    assert not at.exception
    return at


def test_rows_are_filtered_by_reason(data_dir: Path) -> None:
    """Причины видны с числом строк и объяснением; незнакомая причина тоже есть."""
    work = _make_tender(data_dir)
    _write_result(work, [_position("Кабель ВВГ")])
    _reject(
        work,
        [("Монтаж", "работа"), ("Итого", "итоговая строка"), ("Дубль", "дубликат"),
         ("Материалы", "строка-группа")],
    )
    at = _dropped(_open_screen(data_dir))
    assert _reason(at).options == [
        "Все причины: 4", "Заголовки и итоги таблиц: 2", "Работы: 1", "Дубликат: 1",
    ]
    _reason(at).set_value("Заголовки и итоги таблиц").run()
    assert not at.exception
    assert sorted(_names(at)) == ["Итого", "Материалы"]
    assert "поставлять по ним нечего" in _html(at)


def test_restore_ticked_rows(data_dir: Path) -> None:
    """Возвращённая строка уходит из отсеянных и появляется в перечне; «Отменить» возвращает её назад."""
    work = _make_tender(data_dir)
    _write_result(work, [_position("Кабель ВВГ")])
    rows = _reject(work, [("Лоток", "работа"), ("Щит", "работа")])

    at = _dropped(_open_screen(data_dir))
    assert at.button(key="full-restore").disabled
    _tick(at, "Щит").button(key="full-restore").click().run()
    assert not at.exception
    assert any("Возвращено строк: 1" in item.value for item in at.toast)
    assert _names(at) == ["Лоток"]
    _, edits, _ = open_edits(work)
    assert edits.added[0].plain() == rows[1].position
    assert edits.added[0].origin == rows[1].position
    assert [row[2].position.name for row in extra_mod.rejected_rows(work)] == ["Лоток"]

    at.button(key="full-undo").click().run()
    assert not at.exception
    assert open_edits(work)[1].added == []
    assert sorted(_names(at)) == ["Лоток", "Щит"]


def test_rejected_rows_follow_edits(data_dir: Path) -> None:
    """Возвращённая строка не числится отсеянной и после правки, а удалённая видна один раз."""
    work = _make_tender(data_dir)
    _write_result(work, [_position("Кабель ВВГ")])
    rows = _reject(work, [("Лоток", "работа"), ("Щит", "работа")])
    edits = open_edits(work)[1]
    edits.added.append(AddedPosition.of(rows[1].position, origin=rows[1].position, name="Щит новый"))
    save_edits(work / "edits.json", edits)
    assert len(extra_mod.rejected_rows(work)) == 1
    edits = open_edits(work)[1]
    edits.added[0].deleted = True
    save_edits(work / "edits.json", edits)
    assert [row[2].reason for row in extra_mod.rejected_rows(work)] == ["работа", DELETED_REASON]


def test_equal_rejected_rows_return_one_by_one(data_dir: Path) -> None:
    """Из двух одинаковых строк возвращается одна."""
    work = _make_tender(data_dir)
    _write_result(work, [_position("Кабель ВВГ")])
    _reject(work, [("Лоток", "работа"), ("Лоток", "работа")])
    at = _tick(_dropped(_open_screen(data_dir)), "Лоток")
    at.button(key="full-restore").click().run()
    assert not at.exception
    assert len(extra_mod.rejected_rows(work)) == 1


def test_restore_all_found(data_dir: Path) -> None:
    """«Вернуть все найденные» возвращает только видимые строки, а среди прочих строк кнопки нет."""
    work = _make_tender(data_dir)
    _write_result(work, [_position("Кабель ВВГ")])
    _reject(work, [("Лоток", "работа"), ("Итого", "итоговая строка"), ("Щит", "работа")])
    at = _open_screen(data_dir)
    assert "full-restore-all" not in [button.key for button in at.button]
    _reason(_dropped(at)).set_value("Работы").run()
    at.button(key="full-restore-all").click().run()
    assert not at.exception
    assert [item.name for item in open_edits(work)[1].added] == ["Лоток", "Щит"]
    assert [row[2].position.name for row in extra_mod.rejected_rows(work)] == ["Итого"]


def test_restore_deleted_rows(data_dir: Path) -> None:
    """Удалённые строки, и собранная, и добавленная, встают на прежние места."""
    work = _make_tender(data_dir)
    positions = [_position("Кабель ВВГ"), _position("Лоток ЛПМ")]
    _write_result(work, positions)
    edits = open_edits(work)[1]
    edits.added.append(AddedPosition(name="Своя", after_row=0, deleted=True))
    save_edits(work / "edits.json", set_row(edits, 1, positions[1], deleted=True))

    at = _dropped(_open_screen(data_dir))
    assert "Удалено вами: 2" in _reason(at).options
    at.button(key="full-restore-all").click().run()
    assert not at.exception
    _, saved, _ = open_edits(work)
    kept, rejected = final_positions(positions, saved)
    assert [item.name for item in kept] == ["Кабель ВВГ", "Своя", "Лоток ЛПМ"]
    assert rejected == [] and extra_mod.rejected_rows(work) == []


def test_restore_twice_reports_error(data_dir: Path) -> None:
    """Строку уже вернули в другой вкладке: второй раз она не добавляется."""
    work = _make_tender(data_dir)
    _write_result(work, [_position("Кабель ВВГ")])
    rows = _reject(work, [("Лоток", "работа")])
    at = _tick(_dropped(_open_screen(data_dir)), "Лоток")
    save_edits(
        work / "edits.json",
        edits_mod.Edits(
            base=edits_mod.result_version(work / "result.json"), added=[rows[0].position]
        ),
    )
    at.button(key="full-restore").click().run()
    assert not at.exception
    assert any("уже возвращена" in error.value for error in at.error)
    assert len(open_edits(work)[1].added) == 1


def test_stale_edits_block_restore(data_dir: Path) -> None:
    """Правки к прежней сборке: возвращать нельзя, и сказано почему."""
    work = _make_tender(data_dir)
    _write_result(work, [_position("Кабель ВВГ")])
    _reject(work, [("Лоток", "работа")])
    save_edits(
        work / "edits.json", edits_mod.Edits(base=edits_mod.result_version(work / "result.json"))
    )
    _write_result(work, [_position("Кабель ВВГ", quantity=2.0)])

    at = _tick(_dropped(_open_screen(data_dir)), "Лоток")
    assert at.button(key="full-restore").disabled
    assert any("правками к прежней сборке" in item.value for item in at.markdown)


def test_quantity_formatting(data_dir: Path) -> None:
    """Отсутствующее количество — пустая строка."""
    assert extra_mod._node_table(
        [NodeDetail(node="Узел 1", count=2.0, position=_position("Балка", quantity=None))], [""]
    )[0][5] == ""


def _left_file(work: Path) -> None:
    """Неразобранное: одна строка для проверки и одна таблица."""
    row = {
        "text": "7 | Полка навесная | шт. | 4",
        "reason": "таблица не прочитана",
        "file": "doc.pdf",
        "page": 3,
        "table_read": False,
    }
    gap = {"missing": ["5"], "after": "4", "before": "6", "file": "doc.pdf", "page": 2}
    _write(work / "leftovers.json", json.dumps({"rows": [row], "gaps": [gap]}, ensure_ascii=False))


def test_left_tab_shows_rows_sheets_and_gaps(data_dir: Path) -> None:
    """Вкладка «Не разобрано»: строки, непрочитанные таблицы и пропуски номеров."""
    work = _make_tender(data_dir)
    _write_result(work, [_position("Кабель ВВГ")])
    _left_file(work)

    at = _open_screen(data_dir)

    texts = [item.value for item in at.markdown]
    assert "**Проверить: 1**" in texts
    assert "**Таблицы, которые программа не прочла: 1**" in texts
    assert "**Пропуски в нумерации: 1**" in texts
    assert "7 | Полка навесная | шт. | 4" in at.dataframe[1].value.iloc[0].tolist()


def test_left_tab_for_old_tender(data_dir: Path) -> None:
    """Тендер, обработанный до учёта строк: сказано, что сделать."""
    work = _make_tender(data_dir)
    _write_result(work, [_position("Кабель ВВГ")])

    at = _open_screen(data_dir)

    assert any("Обработайте его заново" in info.value for info in at.info)


def test_positions_link_opens_left_tab(data_dir: Path) -> None:
    """На «Перечне» видно, сколько не разобрано; нажатие ведёт на вкладку."""
    work = _make_tender(data_dir)
    _write_result(work, [_position("Кабель ВВГ")])
    _left_file(work)
    at = AppTest.from_file(_APP_FILE, default_timeout=30).run()
    at.selectbox(key="slug").set_value(_SLUG).run()
    at.button(key="screen-Перечень").click().run()

    link = at.button(key="link-left")
    assert link.label == "Не разобрано: строк 1, таблиц 1"
    link.click().run()

    assert not at.exception
    assert "**Проверить: 1**" in [item.value for item in at.markdown]


def test_positions_remind_about_unchecked_files(data_dir: Path) -> None:
    """Над перечнем стоит число непроверенных файлов; нажатие ведёт на «Документы»."""
    work = _make_tender(data_dir)
    _write_result(work, [_position("Кабель ВВГ")])
    unknown = DocumentRecord(path="а.pdf", ext=".pdf", size=1, sha256="a")
    save_inventory(
        Inventory(tender=_SLUG, created_at=datetime.now(), documents=[unknown]), work / "inventory.json"
    )
    at = AppTest.from_file(_APP_FILE, default_timeout=30).run()
    at.selectbox(key="slug").set_value(_SLUG).run()
    at.button(key="screen-Перечень").click().run()

    link = at.button(key="link-doubtful")
    assert link.label.endswith(": 1")
    link.click().run()

    assert not at.exception
    assert at.button(key="doubt-checked-0")
