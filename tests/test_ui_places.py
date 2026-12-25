"""Переход от строки к файлу на «Документах» и обратно, поиск и отбор по источнику."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from docx import Document
from streamlit.testing.v1 import AppTest

import tender.ui
from tender.config import work_dir
from tender.ingest.inventory import DocType, DocumentRecord, Inventory, load_inventory, save_inventory
from tender.schema import (
    Category,
    Position,
    PositionList,
    RejectedPosition,
    SourceRef,
    save_positions,
)
from tender.ui import places
from tender.ui import tabs as tabs_module
from test_ui_file_view import make_pdf

SLUG = "t"
TECH, DRAWING = "папка/техзадание.docx", "папка/чертёж.pdf"
OPEN = ":material/open_in_new: Открыть"


def _position(name: str, *sources: SourceRef, quantity: float = 1.0) -> Position:
    return Position(
        name=name, quantity=quantity, unit="шт", category=Category.MATERIAL, sources=list(sources)
    )


def _inventory(tech: DocType) -> None:
    kinds = {TECH: tech, DRAWING: DocType.SPEC_DRAWING, "письмо.pdf": DocType.PROCUREMENT}
    save_inventory(
        Inventory(
            tender=SLUG,
            created_at=datetime.now(),
            documents=[
                DocumentRecord(
                    path=path, ext=Path(path).suffix, size=1, sha256=path, doc_type=kind, relevant=True
                )
                for path, kind in kinds.items()
            ],
        ),
        work_dir(SLUG) / "inventory.json",
    )


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Тендер: одна строка из технического задания, одна с чертежа, одна отброшенная."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    raw = tmp_path / "tenders" / SLUG / "raw"
    raw.mkdir(parents=True)
    (raw / "а.pdf").write_bytes(b"1")
    folder = work_dir(SLUG)
    (folder / "files" / "папка").mkdir(parents=True)
    make_pdf(folder / "files" / DRAWING, 3)
    document = Document()
    table = document.add_table(rows=3, cols=2)
    for number, row in enumerate(table.rows):
        row.cells[0].text, row.cells[1].text = f"Ячейка {number}", str(number)
    document.save(str(folder / "files" / TECH))
    _inventory(DocType.TECH_PART)

    drawing = SourceRef(file=DRAWING, page=2, snippet="Муфта | 2")
    save_positions(
        folder / "result.json",
        PositionList(
            tender=SLUG,
            origin="pipeline",
            positions=[
                _position("Кабель силовой медный", SourceRef(file=TECH, table=1, row=2)),
                _position("Муфта концевая", drawing, quantity=2),
            ],
        ),
    )
    rejected = [
        RejectedPosition(position=_position("Щит", drawing), reason="существующее оборудование"),
        RejectedPosition(position=_position("Рубильник"), reason="существующее оборудование"),
    ]
    (folder / "rejected.json").write_text(
        "[" + ",".join(item.model_dump_json() for item in rejected) + "]", encoding="utf-8"
    )
    save_positions(
        tmp_path / "gold" / f"{SLUG}.json",
        PositionList(
            tender=SLUG,
            origin="gold",
            positions=[_position("Лампа", SourceRef(file="к.xlsx", sheet="Мат", row=7))],
        ),
    )
    return folder


def _open(screen: str) -> AppTest:
    at = AppTest.from_file(
        Path(tender.ui.__file__).with_name("app.py"), default_timeout=30
    ).run()
    at.button(key=f"screen-{screen}").click().run()
    assert not at.exception
    return at


def _html(at: AppTest) -> str:
    return " ".join(str(block.proto.body) for block in at.get("html"))


def _names(at: AppTest) -> list[str]:
    return at.dataframe[0].value["Наименование"].tolist()


def test_table_shows_file_and_origin(work: Path) -> None:
    """У каждой строки видны файл, кнопка и источник."""
    frame = _open("Перечень").dataframe[0].value
    assert frame["Файл"].tolist() == ["техзадание.docx", "чертёж.pdf"]
    assert frame["Документ"].tolist() == [OPEN, OPEN]
    assert frame["Откуда"].tolist() == ["Из технического задания", "Из других документов"]


def test_origin_filter_keeps_rows_to_check(work: Path) -> None:
    """Отбор оставляет строки не из технического задания; перечень не меняется."""
    before = (work / "result.json").read_bytes()
    at = _open("Перечень")
    at.selectbox(key="filter-origin").set_value("Из других документов").run()
    assert not at.exception
    assert _names(at) == ["Муфта концевая"]
    assert (work / "result.json").read_bytes() == before


def test_no_tech_part_is_explained(work: Path) -> None:
    """Без технического задания строки не помечаются, и сказано почему."""
    _inventory(DocType.SPEC_DRAWING)
    at = _open("Перечень")
    assert "Технического задания среди документов тендера нет" in _html(at)
    assert "filter-origin" not in [box.key for box in at.selectbox]
    assert "Откуда" not in at.dataframe[0].proto.column_order


def test_search_words_in_any_order_and_by_file(work: Path) -> None:
    """Слова запроса ищутся в любом порядке, файл выбирается отдельно."""
    at = _open("Перечень")
    at.text_input(key="filter-text").set_value("медный кабель").run()
    assert _names(at) == ["Кабель силовой медный"]
    # Имя файла в поиск по названию не входит.
    at.text_input(key="filter-text").set_value("чертёж").run()
    assert not at.dataframe
    at.text_input(key="filter-text").set_value("").run()
    file = next(box for box in at.selectbox if (box.key or "").startswith("filter-file-"))
    file.set_value(DRAWING).run()
    assert not at.exception
    assert _names(at) == ["Муфта концевая"]


def test_open_place_and_go_back(work: Path) -> None:
    """Из отброшенной строки открывается PDF на её странице; «Назад» возвращает поиск."""
    at = _open("Не вошло в перечень")
    at.text_input(key=f"search-rejected-{SLUG}").set_value("щит").run()
    assert "link-open-file-1" not in [button.key for button in at.button]
    at.button(key="link-open-file-0").click().run()
    assert not at.exception
    assert at.header[0].value == "Документы"
    assert at.number_input(key="file-page").value == 2
    # В списке остался только нужный файл.
    assert at.text_input(key=f"search-files-{SLUG}").value == DRAWING
    assert "письмо.pdf" not in _html(at)

    at.button(key="place-back").click().run()
    assert not at.exception
    assert at.header[0].value == "Не вошло в перечень"
    assert at.text_input(key=f"search-rejected-{SLUG}").value == "щит"


def test_all_files_after_place(work: Path) -> None:
    """«Все файлы» убирает место и показывает весь список."""
    at = _open("Не вошло в перечень")
    at.button(key="link-open-file-0").click().run()
    at.button(key="place-close").click().run()
    assert not at.exception
    assert "письмо.pdf" in _html(at)
    assert "place-back" not in [button.key for button in at.button]


def test_restore_updates_rejected_screen(work: Path) -> None:
    """После «Вернуть» и перехода на другой экран строка здесь больше не стоит."""
    at = _open("Не вошло в перечень")
    at.button(key="link-restore-file-0").click().run()
    assert "link-restore-file-0" not in [button.key for button in at.button]
    at.button(key="screen-Перечень").click().run()
    assert "Щит" in _names(at)
    at.button(key="screen-Не вошло в перечень").click().run()
    assert "link-restore-file-0" not in [button.key for button in at.button]
    assert "link-restore-file-1" in [button.key for button in at.button]


def test_restore_found_only(work: Path) -> None:
    """При поиске кнопка группы возвращает только видимые строки."""
    at = _open("Не вошло в перечень")
    at.text_input(key=f"search-rejected-{SLUG}").set_value("щит").run()
    button = at.button(key="restore-group-0")
    assert button.label == "Вернуть найденные"
    button.click().run()
    at.text_input(key=f"search-rejected-{SLUG}").set_value("").run()
    assert "Рубильник" in _html(at)


def test_quality_shows_file_and_book_place(work: Path) -> None:
    """У лишней строки виден файл, у пропущенной — место в книге; поиск действует на обе."""
    at = _open("Качество")
    at.button(key="quality-run").click().run()
    assert not at.exception
    missed, extras = at.dataframe[0].value, at.dataframe[1].value
    assert missed["Место в книге"].tolist() == ["лист «Мат», строка 7"]
    assert extras["Файл"].tolist() == ["техзадание.docx", "чертёж.pdf"]
    assert extras["Документ"].tolist() == [OPEN, OPEN]
    at.text_input(key=f"search-quality-{SLUG}").set_value("муфта").run()
    assert not at.exception
    assert at.dataframe[0].value["Наименование"].tolist() == ["Муфта концевая"]


def test_click_in_table_opens_its_row(monkeypatch: pytest.MonkeyPatch) -> None:
    """Кнопка таблицы открывает место своей строки; у строки без файла ничего не происходит."""
    state = {"k": {"row": 1}, "screen": "Перечень"}
    monkeypatch.setattr(places.st, "session_state", state)
    opened, remembered = [], []
    monkeypatch.setattr(places, "open_place", lambda slug, place: opened.append((slug, place)))
    place = places.Place(SourceRef(file=DRAWING), "Муфта")
    places.open_clicked(SLUG, "k", [None, place], remembered.append)
    assert opened == [(SLUG, place)] and remembered == [1]
    state["k"] = {"row": 0}
    places.open_clicked(SLUG, "k", [None, place], remembered.append)
    assert len(opened) == 1 and remembered == [1]


def test_missing_file_is_named(work: Path) -> None:
    """Файл убрали из тендера: экран говорит об этом и не падает."""
    at = _open("Не вошло в перечень")
    _inventory(DocType.TECH_PART)
    inventory = (work / "inventory.json").read_text(encoding="utf-8").replace(DRAWING, "другой.pdf")
    (work / "inventory.json").write_text(inventory, encoding="utf-8")
    at.button(key="link-open-file-0").click().run()
    assert not at.exception
    assert "уже нет" in at.warning[0].value


def test_back_restores_whole_file_list(work: Path) -> None:
    """После «Назад» «Документы» снова показывают все файлы, а не один."""
    at = _open("Не вошло в перечень")
    at.button(key="link-open-file-0").click().run()
    at.button(key="place-back").click().run()
    at.button(key="screen-Документы").click().run()
    assert not at.exception
    assert at.text_input(key=f"search-files-{SLUG}").value == ""
    assert "письмо.pdf" in _html(at)


def test_search_keeps_files_to_check(work: Path) -> None:
    """Поиск файла не прячет блок «Проверьте файлы»."""
    path = work / "inventory.json"
    inventory = load_inventory(path)
    inventory.documents[2].doc_type = DocType.UNKNOWN
    inventory.documents[2].relevant = False
    save_inventory(inventory, path)
    at = _open("Документы")
    assert "Проверьте файлы: 1" in _html(at)
    at.text_input(key=f"search-files-{SLUG}").set_value("чертёж").run()
    assert not at.exception
    assert "Проверьте файлы: 1" in _html(at)


def test_start_tab_is_kept_while_tabs_live(monkeypatch: pytest.MonkeyPatch) -> None:
    """Начальная вкладка не меняется вслед за нажатиями: иначе Streamlit теряет нажатие."""
    state: dict = {}
    defaults = []

    def fake(labels, default, key, on_change):
        defaults.append(default)
        state.setdefault(key, default)
        return [SimpleNamespace(open=label == state[key]) for label in labels]

    monkeypatch.setattr(tabs_module.st, "session_state", state)
    monkeypatch.setattr(tabs_module.st, "tabs", fake)
    tabs_module.remembered_tabs(["а", "б"], "k")
    state["k"] = "б"
    tabs_module.remembered_tabs(["а", "б"], "k")
    assert defaults == ["а", "а"]
    # Ушли на другой экран и вернулись.
    del state["k"]
    tabs_module.remembered_tabs(["а", "б"], "k")
    assert defaults[-1] == "б"
    # Число в названии изменилось: открытая вкладка остаётся.
    tabs_module.remembered_tabs(["а", "б: 2"], "k")
    assert defaults[-1] == "б: 2"
