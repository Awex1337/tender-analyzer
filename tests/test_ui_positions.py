"""Экран «Перечень»: таблица, фильтры и выбор строки на синтетических данных."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

import tender.ui
from tender.ingest.inventory import DocType, DocumentRecord, Inventory, save_inventory
from tender.schema import Branch, Category, Position, PositionList, SourceRef, save_positions

_SLUG = "test"

# Ожидаемый порядок столбцов таблицы перечня.
COLUMNS: tuple[str, ...] = (
    "Наименование",
    "Состав",
    "Марка",
    "Кол-во",
    "Ед.",
    "Объект",
    "Файл",
    "Откуда",
    "Проверить",
    "Правка",
    "Категория",
    "Группа",
    "Примечание",
)

# Сообщение, когда перечень ещё не собран.
NO_RESULT = "Перечня ещё нет: сначала обработайте тендер."


def _positions() -> list[Position]:
    """Четыре позиции: две требуют проверки, две нет."""
    return [
        Position(
            name="Балка",
            mark="Б1",
            quantity=1.5,
            unit="т",
            category=Category.MATERIAL,
            group="Металл",
            qty_conflict=True,
        ),
        Position(
            name="Кабель",
            quantity=120.0,
            unit="м",
            category=Category.MATERIAL,
            group="Электрика",
            flags=["ocr"],
        ),
        Position(
            name="Насос",
            quantity=2.0,
            unit="шт",
            category=Category.EQUIPMENT,
            group="Оборудование",
            customer_supplied=True,
            note="поставка Заказчика",
        ),
        Position(
            name="Лист стальной",
            quantity=3.0,
            unit="т",
            category=Category.MATERIAL,
            group="Металл",
        ),
    ]


def _make_tender(data_dir: Path) -> Path:
    """Каталог тендера с ``raw`` и рабочим каталогом с ``result.json``."""
    raw = data_dir / "tenders" / _SLUG / "raw"
    raw.mkdir(parents=True)
    (raw / "spec.pdf").write_bytes(b"%PDF-1.4\n")
    work = data_dir / "work" / _SLUG
    work.mkdir(parents=True)
    save_positions(
        work / "result.json",
        PositionList(tender=_SLUG, origin="pipeline", positions=_positions()),
    )
    return work


def _open_screen(at: AppTest) -> AppTest:
    """Запустить приложение, открыть экран «Перечень» и выбрать тендер."""
    at.button(key="screen-Перечень").click().run()
    assert not at.exception
    at.selectbox(key="slug").set_value(_SLUG).run()
    assert not at.exception
    return at


@pytest.fixture
def app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[AppTest, Path]:
    """Приложение с одним тендером и его рабочий каталог."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    work = _make_tender(tmp_path)
    at = AppTest.from_file(
        Path(tender.ui.__file__).with_name("app.py"), default_timeout=30
    ).run()
    assert not at.exception
    return _open_screen(at), work


def test_shows_count_and_table(app: tuple[AppTest, Path]) -> None:
    """Заголовок с числом позиций и таблица из четырёх строк."""
    at, _ = app
    assert any("Позиций 4, проверить 2" in element.value for element in at.markdown)

    frame = at.dataframe[0].value
    assert isinstance(frame, pd.DataFrame)
    assert len(frame) == 4
    assert tuple(frame.columns) == COLUMNS
    assert frame["Наименование"].tolist() == [
        "Балка",
        "Кабель",
        "Насос",
        "Лист стальной",
    ]
    assert frame["Марка"].tolist() == ["Б1", "", "", ""]
    assert frame["Проверить"].tolist()[:2] == [
        "Количества в документах расходятся",
        "Прочитано со скана",
    ]
    assert frame["Ед."].tolist() == ["т", "м", "шт", "т"]
    assert frame["Кол-во"].tolist() == ["1,5", "120", "2", "3"]
    assert frame["Категория"].tolist() == ["Материал", "Материал", "Оборудование", "Материал"]
    assert frame["Группа"].tolist() == ["Металл", "Электрика", "Оборудование", "Металл"]
    assert frame["Примечание"].tolist() == ["", "", "поставка Заказчика; оборудование Заказчика", ""]


def test_check_filter_leaves_two_rows(app: tuple[AppTest, Path]) -> None:
    """Отбор «только требующие проверки» оставляет две строки и сбрасывает выбор."""
    at, _ = app
    before = at.session_state.get("table-no", 0)

    at.checkbox(key="filter-check").check().run()
    assert not at.exception
    assert len(at.dataframe[0].value) == 2
    assert at.session_state["table-no"] == before + 1


def test_text_search_narrows_table(app: tuple[AppTest, Path]) -> None:
    """Поиск по наименованию оставляет только подходящие строки."""
    at, _ = app
    at.text_input(key="filter-text").set_value("кабел").run()
    assert not at.exception

    frame = at.dataframe[0].value
    assert frame["Наименование"].tolist() == ["Кабель"]


def test_click_shows_window(app: tuple[AppTest, Path]) -> None:
    """Нажатие на строку показывает окно с правкой и источником; галочка окна не открывает."""
    at, _ = app
    at.session_state["positions-0"] = {
        "selection": {"rows": [1], "columns": [], "cells": []}
    }
    at.run()
    assert not at.exception
    assert not any("Источника нет" in element.value for element in at.info)
    at.session_state["positions-0"] = {
        "selection": {"rows": [1], "columns": [], "cells": [[1, "Марка"]]}
    }
    at.run()
    assert not at.exception
    assert at.text_input(key="edit-name-0-1").value == "Кабель"
    assert any("Источника нет" in element.value for element in at.info)


def test_click_on_cell_opens_row(app: tuple[AppTest, Path]) -> None:
    """После нажатия на ячейку действия работают с этой строкой, а с галочками с отмеченными."""
    at, _ = app
    at.session_state["positions-0"] = {
        "selection": {"rows": [], "columns": [], "cells": [[1, "Марка"]]}
    }
    at.run()
    assert at.text_input(key="edit-name-0-1").value == "Кабель"
    assert any("Выбрано строк: 1" in element.value for element in at.markdown)
    # Выбор ячейки снят, поэтому на неё можно нажать ещё раз.
    assert at.session_state["positions-0"]["selection"]["cells"] == []
    at.session_state["positions-0"] = {
        "selection": {"rows": [0, 2], "columns": [], "cells": [[1, "Марка"]]}
    }
    at.run()
    assert not at.exception
    assert any("Выбрано строк: 2" in element.value for element in at.markdown)


def _window(at: AppTest) -> str:
    return next(item.value for item in at.markdown if item.value.startswith("Строка "))


def test_window_steps_to_neighbours(app: tuple[AppTest, Path]) -> None:
    """В окне листают строки; после возврата на экран открыта та же."""
    at, _ = app
    at.session_state["positions-0"] = {"selection": {"rows": [], "columns": [], "cells": [[2, "Ед."]]}}
    at.run()
    assert _window(at) == "Строка 3 из 4"
    at.button(key="window-next").click().run()
    assert _window(at) == "Строка 4 из 4"
    assert at.button(key="window-next").disabled
    at.button(key="window-previous").click().run()
    at.button(key="window-previous").click().run()
    assert at.text_input(key="edit-name-0-1").value == "Кабель"
    at.button(key="screen-Качество").click().run()
    at.button(key="screen-Перечень").click().run()
    assert not at.exception
    assert _window(at) == "Строка 2 из 4"


def test_window_shows_next_row_after_delete(app: tuple[AppTest, Path]) -> None:
    """Строку удалили из окна: показана та, что встала на её место."""
    at, _ = app
    at.session_state["positions-0"] = {"selection": {"rows": [], "columns": [], "cells": [[1, "Ед."]]}}
    at.run()
    at.button(key="danger-delete-0-1").click().run()
    assert not at.exception
    assert _window(at) == "Строка 2 из 3"
    assert at.text_input(key="edit-name-1-2").value == "Насос"


def test_ticks_are_kept_after_other_screen(app: tuple[AppTest, Path]) -> None:
    """Галочки и поиск на месте после ухода на другой экран."""
    at, _ = app
    at.text_input(key="filter-text").set_value("а").run()
    key = f"positions-{at.session_state['table-no']}"
    at.session_state[key] = {"selection": {"rows": [0, 1], "columns": [], "cells": []}}
    at.run()
    at.button(key="screen-Качество").click().run()
    at.button(key="screen-Перечень").click().run()
    assert not at.exception
    assert at.text_input(key="filter-text").value == "а"
    assert any("Выбрано строк: 2" in element.value for element in at.markdown)


def test_new_assembly_forgets_choice(app: tuple[AppTest, Path]) -> None:
    """Перечень собрали заново: прежний номер строки указал бы на другую."""
    at, work = app
    at.session_state["positions-0"] = {"selection": {"rows": [0, 1], "columns": [], "cells": []}}
    at.run()
    path = work / "result.json"
    path.write_bytes(path.read_bytes() + b"\n")
    at.run()
    assert not at.exception
    assert not any("Выбрано строк" in element.value for element in at.markdown)


def test_nothing_is_chosen_after_last_tick_removed(app: tuple[AppTest, Path]) -> None:
    """Сняли последнюю галочку: старая ячейка не считается выбором, новая считается."""
    at, _ = app

    def select(rows: list[int], cells: list[list]) -> None:
        at.session_state["positions-0"] = {
            "selection": {"rows": rows, "columns": [], "cells": cells}
        }
        at.run()
        assert not at.exception

    select([2], [[0, "Наименование"]])
    select([], [[0, "Наименование"]])
    for _ in range(2):
        assert at.button(key="danger-rows-delete").disabled
        assert not any("Выбрано строк" in element.value for element in at.markdown)
        at.run()
    select([], [[0, "Марка"]])
    assert at.text_input(key="edit-name-0-0").value == "Балка"


def test_link_to_rejected(app: tuple[AppTest, Path]) -> None:
    """Число не вошедших строк ведёт к отсеянным в «Полном перечне»."""
    at, _ = app
    button = at.button(key="link-rejected")
    assert button.label == "Не вошло в перечень: 0"
    button.click().run()
    assert at.header[0].value == "Полный перечень"


def test_problems_summary(app: tuple[AppTest, Path]) -> None:
    """Над перечнем видно, какие документы не прочитаны."""
    at, work = app
    documents = [
        DocumentRecord(path="чертёж.dwg", ext=".dwg", size=1, sha256="1",
                       doc_type=DocType.SPEC_DRAWING, relevant=True),
    ]
    save_inventory(Inventory(tender=_SLUG, created_at="2026-01-01T00:00:00", documents=documents), work / "inventory.json")
    at.run()
    assert not at.exception
    assert "Не прочитаны: 1" in " ".join(str(block.proto.body) for block in at.get("html"))


def test_without_result_shows_info(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Без ``result.json`` экран сообщает, что перечня ещё нет."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    raw = tmp_path / "tenders" / _SLUG / "raw"
    raw.mkdir(parents=True)
    (raw / "spec.pdf").write_bytes(b"%PDF-1.4\n")

    at = AppTest.from_file(
        Path(tender.ui.__file__).with_name("app.py"), default_timeout=30
    ).run()
    assert not at.exception
    at = _open_screen(at)
    assert any(NO_RESULT in element.value for element in at.info)


def test_check_rows_match_export_sheet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Число спорных позиций равно числу строк листа «Проверка» в выгрузке."""
    from tender.export.result_xlsx import export_result_xlsx

    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    positions = _positions()
    path = tmp_path / "book.xlsx"
    export_result_xlsx(positions, [], [], path)

    sheet = pd.read_excel(path, sheet_name="Проверка")
    assert len(sheet) == sum(
        1 for position in positions if position.qty_conflict or position.flags
    )


def _with_jobs(work: Path) -> list[Position]:
    rows = [
        *_positions(),
        Position(name="Монтаж балки", quantity=1.0, unit="шт", category=Category.WORK, group="Демонтаж"),
        Position(name="Кран", quantity=1.0, category=Category.MACHINE, group="Машины и механизмы"),
    ]
    save_positions(work / "result.json", PositionList(tender=_SLUG, origin="pipeline", positions=rows))
    return rows


def _shown(at: AppTest) -> list[str]:
    return list(at.dataframe[0].value["Наименование"]) if at.dataframe else []


def test_parts_are_shown_separately(app: tuple[AppTest, Path]) -> None:
    """Работы и машины стоят в своих частях, в поставке их нет."""
    from tender.ui.rows import Part

    at, work = app
    assert any("обработайте его заново" in text for text in [
        item.value for item in at.button_group(key=f"part-{_SLUG}").set_value(Part.WORKS).run().info
    ])
    _with_jobs(work)
    at.run()
    assert _shown(at) == ["Монтаж балки"]
    at.button_group(key=f"part-{_SLUG}").set_value(Part.MACHINES).run()
    assert not at.exception
    assert _shown(at) == ["Кран"]
    at.button_group(key=f"part-{_SLUG}").set_value(Part.SUPPLY).run()
    assert _shown(at) == [position.name for position in _positions()]


def test_file_is_shown_in_every_part(app: tuple[AppTest, Path]) -> None:
    """Файл строки виден у материалов, работ и машин."""
    from tender.ui.rows import Part

    at, work = app
    rows = _with_jobs(work)
    for row in rows:
        row.sources = [SourceRef(file=f"Том/{row.name}.pdf", page=1)]
    save_positions(work / "result.json", PositionList(tender=_SLUG, origin="pipeline", positions=rows))
    for part in Part:
        at.button_group(key=f"part-{_SLUG}").set_value(part).run()
        assert not at.exception
        frame = at.dataframe[0].value
        assert list(frame["Файл"]) == [f"{name}.pdf" for name in frame["Наименование"]]


def test_new_row_goes_to_open_part(app: tuple[AppTest, Path]) -> None:
    """Строка, добавленная в части «Работы», — работа."""
    from tender.edits import open_edits
    from tender.ui.rows import Part

    at, work = app
    _with_jobs(work)
    at.button_group(key=f"part-{_SLUG}").set_value(Part.WORKS).run()
    at.button(key="insert-end").click().run()
    field = next(item for item in at.text_input if item.key.startswith("add-name-"))
    field.set_value("Окраска балки")
    at.button(key="add-save").click().run()
    assert not at.exception
    assert open_edits(work)[1].added[0].category is Category.WORK
    assert "Окраска балки" in _shown(at)


def test_row_moves_to_other_part_by_category(app: tuple[AppTest, Path]) -> None:
    """Смена категории переносит строку: программа могла ошибиться частью."""
    from tender.edits import open_edits, set_row
    from tender.ui.rows import Part, build_rows, part_rows

    _, work = app
    rows = _with_jobs(work)
    positions, edits, _ = open_edits(work)
    edits = set_row(edits, 4, positions[4], after=rows[4].model_copy(update={"category": Category.MATERIAL}))
    shown = build_rows(positions, edits)
    assert [row.index for row in part_rows(shown, Part.WORKS)] == []
    assert 4 in [row.index for row in part_rows(shown, Part.SUPPLY)]


def _with_kit(work: Path) -> None:
    """Перечень с изделием из двух частей и двумя размерами под общим названием."""
    kit = Branch(title="Шкаф управления", table=1, row=1)
    pipe = Branch(kind="sizes", title="Труба", table=1, row=5)

    def row(name: str, number: int, **kwargs: object) -> Position:
        source = SourceRef(file="spec.docx", table=1, row=number)
        return Position(name=name, quantity=1.0, unit="шт", category=Category.EQUIPMENT, sources=[source], **kwargs)

    rows = [
        row("Шкаф управления", 1),
        row("Реле", 2, branch=kit),
        row("Автомат", 3, branch=kit),
        row("Насос", 4),
        row("Труба 50", 6, branch=pipe),
        row("Труба 80", 7, branch=pipe),
    ]
    save_positions(work / "result.json", PositionList(tender=_SLUG, origin="pipeline", positions=rows))


def _folded(at: AppTest) -> AppTest:
    at.run()
    at.button_group(key="positions-view-kind").set_value("Укрупнённый").run()
    assert not at.exception
    return at


def test_folded_list_opens_and_closes(app: tuple[AppTest, Path]) -> None:
    """Подробный перечень прежний, в укрупнённом части спрятаны и открываются одной кнопкой."""
    at, work = app
    _with_kit(work)
    at.run()
    assert len(_shown(at)) == 6
    _folded(at)
    assert _shown(at) == ["Шкаф управления", "Насос", "Труба"]
    assert at.dataframe[0].value["Состав"].tolist() == ["+ 2 части", "", "+ 2 размера"]
    at.button(key="branches-open").click().run()
    assert [name.strip("\u2003↳ ") for name in _shown(at)] == [
        "Шкаф управления", "Реле", "Автомат", "Насос", "Труба", "Труба 50", "Труба 80",
    ]
    at.button(key="branches-close").click().run()
    assert not at.exception
    assert len(_shown(at)) == 3


def test_search_finds_hidden_part(app: tuple[AppTest, Path]) -> None:
    """Часть находится поиском и в свёрнутой ветке, вместе со своим изделием."""
    at, work = app
    _with_kit(work)
    _folded(at)
    next(item for item in at.text_input if item.key == "filter-text").set_value("Реле").run()
    assert [name.strip("\u2003↳ ") for name in _shown(at)] == ["Шкаф управления", "Реле"]


def test_part_is_taken_out_and_returned(app: tuple[AppTest, Path]) -> None:
    from tender.edits import open_edits

    at, work = app
    _with_kit(work)
    _folded(at)
    at.button(key="branches-open").click().run()

    def choose(number: int) -> None:
        key = f"positions-{at.session_state['table-no']}"
        at.session_state[key] = {"selection": {"rows": [number], "columns": [], "cells": []}}
        at.run()

    choose(1)
    at.button(key="rows-apart").click().run()
    assert not at.exception
    assert [row.apart for row in open_edits(work)[1].rows] == [True]
    assert "Реле" in _shown(at)
    choose(_shown(at).index("Реле"))
    assert at.button(key="rows-apart").label == "Вернуть в состав"
    at.button(key="rows-apart").click().run()
    assert open_edits(work)[1].rows == []
    assert "Реле" not in _shown(at)


@pytest.mark.parametrize("sites", [("Полевая", "Озёрная"), ("", "")])
def test_window_names_the_site(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sites: tuple[str, str]
) -> None:
    """Когда объектов несколько, в окне строки написано, к какому она относится."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    work = _make_tender(tmp_path)
    rows = [Position(name="Насос", quantity=1, unit="шт", site=site) for site in sites]
    save_positions(work / "result.json", PositionList(tender=_SLUG, origin="pipeline", positions=rows))
    at = AppTest.from_file(Path(tender.ui.__file__).with_name("app.py"), default_timeout=30)
    at.run()
    at.session_state[f"positions-{_SLUG}-window"] = 0
    _open_screen(at)
    text = " ".join(str(item.proto.body) for item in at.get("html"))
    assert ("Объект: Полевая" in text) == bool(sites[0])
    assert ("Объект:" in text) == bool(sites[0])
