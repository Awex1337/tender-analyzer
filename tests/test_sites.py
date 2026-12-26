"""Тесты объектов тендера: одинаковые позиции разных подстанций и зданий не склеиваются."""

from __future__ import annotations

import random
from pathlib import Path

import pytest
from docx import Document

from tender.assemble.pipeline import run_assemble
from tender.config import work_dir
from tender.extract.base import MachineItem, WorkItem
from tender.extract.docx_tables import extract as extract_docx
from tender.extract.pdf_spec import TableContext, table_positions
from tender.extract.run import run_extract
from tender.full_list import State, load_full_rows
from tender.ingest.inventory import DocumentRecord
from tender.ingest.pipeline import build_inventory
from tender.pdf.table import RawTable
from tender.schema import Category, Position, PositionList, SourceRef, load_positions, save_positions
from tender.sites import assign_sites, differ, names_site

_A = "ПС 110 кВ Луговая"
_B = "ПС 110 кВ Заречная"


def _row(
    name: str = "Кабель ВВГнг 4х2,5",
    quantity: float | None = 100,
    file: str = "тч.docx",
    *,
    section: str | None = None,
    site: str | None = None,
    page: int | None = None,
    table: int = 1,
    row: int = 1,
    title: str | None = None,
) -> Position:
    source = SourceRef(file=file, page=page, table=table, row=row, sheet_title=title)
    return Position(name=name, quantity=quantity, unit="м", section=section, site=site, sources=[source])


def _sites(*rows, heads: dict[str, str] | None = None) -> list[str | None]:
    assign_sites(rows, heads or {})
    return [row.site for row in rows]


@pytest.mark.parametrize(
    "text",
    [
        _A,
        "Состав поставки на ПС\xa0110/10 кВ «Луговая»",
        "реконструкция подстанции Луговой",
        "СХЕМА ПС 110 КВ ЛУГОВАЯ. ТОМ 1",
        "ПС № 14",
        "ТП-123",
        "РП-5",
        "Корпус 2",
        "Жилой дом № 5",
        "Отопление. Здание ОПУ",
        "ПС 110 кВ Планерная",
    ],
)
def test_names_site(text: str) -> None:
    assert names_site(text)


@pytest.mark.parametrize(
    "text",
    [
        None,
        "",
        "Оборудование ПС",
        "ПС 110 кВ. Спецификация",
        "ПС 110 кВ Спецификация оборудования",
        "ПС ОРУ 110 кВ",
        "подстанция Заказчика",
        "КТП-630",
        "КТП-250/10/0,4",
        "РП 10 кВ",
        "корпус 2 шт",
        "Корпус IP54",
        "в зданиях (ОПУ, ЗРУ)",
        "Пожарная сигнализация",
    ],
)
def test_other_text_is_not_a_site(text: str | None) -> None:
    assert not names_site(text)


def test_site_comes_from_caption_in_any_case() -> None:
    """Падеж, кавычки и напряжение названия не меняют, лишние слова шапки отбрасываются."""
    rows = [
        _row(section=f"Поставка на {_A}"),
        _row(section="Кабели подстанции «Луговой»"),
        _row(section="ПС 110 кВ Луговая Формула Ссылка"),
        _row(section=f"Поставка на {_B}."),
    ]
    assert _sites(*rows) == [_A, _A, _A, _B]


def test_single_site_is_not_shown() -> None:
    assert _sites(_row(section=_A), _row(section=None), _row(section=_A)) == [None, None, None]


def test_site_of_file_name_and_folder() -> None:
    """В имени файла слова «ПС» часто нет: ищется название, известное по другим документам."""
    rows = [
        _row(section=_A),
        _row(section=_B),
        _row(file="проект/Том 1 (Луговая)_изм1.pdf", page=3),
        _row(file="Заречная/спецификация.pdf", page=3),
        _row(file="проект/общий том.pdf", page=3),
        _row(file="проект/Луговая и Заречная.pdf", page=3),
    ]
    assert _sites(*rows) == [_A, _B, _A, _B, None, None]


def test_site_of_title_page_and_stamp() -> None:
    """Титул и штамп берутся, если объект назван один: в имени проекта бывают все сразу."""
    both = f"Замена защит на {_A}, {_B}"
    rows = [
        _row(file="1.pdf", page=5),
        _row(file="2.pdf", page=5),
        _row(file="3.pdf", page=5),
        _row(file="4.pdf", page=5, title=f"{_B}. План"),
    ]
    heads = {"1.pdf": f"Том 1\n{_A}\nПояснительная записка", "2.pdf": f"Том 2 {_B}", "3.pdf": both, "4.pdf": both}
    assert _sites(*rows, heads=heads) == [_A, _B, None, _B]


def test_address_on_title_is_not_a_building() -> None:
    rows = [_row(file="1.pdf", page=5), _row(file="2.pdf", page=5)]
    assert _sites(*rows, heads={"1.pdf": "ул. Садовая, дом 5", "2.pdf": "ул. Садовая, дом 7"}) == [None, None]


def test_caption_beats_file_and_shared_table_is_unclear() -> None:
    rows = [
        _row(file="Луговая.docx", section=_A),
        _row(file="Луговая.docx", section=f"Поставка на {_B}"),
        _row(file="Луговая.docx", section=f"{_A} и Заречная"),
    ]
    assert _sites(*rows) == [_A, _B, None]


def test_building_and_station_do_not_argue() -> None:
    assert differ(_A, _B)
    assert differ("Корпус 1", "Корпус 2")
    assert not differ(_A, "Здание ОПУ")
    assert not differ(_A, None)
    rows = [_row(section=f"{_A}. Корпус 1"), _row(section=f"{_A}. Корпус 2"), _row(section=_B)]
    assert _sites(*rows) == [f"{_A}, Корпус 1", f"{_A}, Корпус 2", _B]


def test_numbered_names_are_different() -> None:
    rows = [_row(section="ПС 35 кВ Озеро-1"), _row(section="ПС 35 кВ Озеро-2")]
    assert _sites(*rows) == ["ПС 35 кВ Озеро-1", "ПС 35 кВ Озеро-2"]


def test_heading_continues_on_next_page() -> None:
    """Раздел объекта действует на продолжение таблицы, но не через пропущенные страницы."""
    rows = [
        _row(file="1.pdf", page=1, site=_A),
        _row(file="1.pdf", page=2, table=2),
        _row(file="1.pdf", page=3, table=3, site=_B),
        _row(file="1.pdf", page=9, table=4),
    ]
    assert _sites(*rows) == [_A, _A, _B, None]


def _read_docx(tmp_path: Path, build) -> object:
    document = Document()
    build(document)
    path = tmp_path / "тч.docx"
    document.save(path)
    return extract_docx(DocumentRecord(path="тч.docx", ext=".docx", size=0, sha256="0" * 64), path)


def _fill(document, rows: list[tuple[str, ...]]) -> None:
    table = document.add_table(rows=len(rows), cols=len(rows[0]))
    for number, cells in enumerate(rows):
        for column, text in enumerate(cells):
            table.cell(number, column).text = text


_HEADER = ("№", "Наименование", "Ед. изм.", "Кол-во")
_CABLE = ("1", "Кабель ВВГнг 4х2,5", "м", "100")


def test_docx_heading_inside_table_survives_next_group(tmp_path: Path) -> None:
    """Под строкой с объектом бывают свои разделы: они его не отменяют."""

    def build(document) -> None:
        document.add_paragraph("Спецификация")
        _fill(
            document,
            [_HEADER, ("", _A, "", ""), ("", "Кабели", "", ""), _CABLE, ("", _B, "", ""), ("", "Кабели", "", ""), _CABLE],
        )

    rows = _read_docx(tmp_path, build).positions
    assert _sites(*rows) == [_A, _B]


def test_docx_chapter_names_the_site(tmp_path: Path) -> None:
    """Объект назван в заголовке раздела, а подпись таблицы о нём молчит."""

    def build(document) -> None:
        for name in (_A, _B):
            document.add_heading(f"Поставка для {name}", level=1)
            document.add_heading("Кабели", level=2)
            document.add_paragraph("Таблица. Кабели")
            _fill(document, [_HEADER, _CABLE])
        document.add_heading("Общие требования", level=1)
        document.add_paragraph("Таблица. Кабели")
        _fill(document, [_HEADER, _CABLE])

    rows = _read_docx(tmp_path, build).positions
    assert _sites(*rows) == [_A, _B, None]


def test_pdf_heading_inside_table() -> None:
    table = RawTable(
        page=1,
        header=list(_HEADER),
        roles={"pos": 0, "name": 1, "unit": 2, "qty": 3},
        rows=[["", _A, "", ""], ["", "Кабели", "", ""], list(_CABLE), ["", _B, "", ""], list(_CABLE)],
    )
    rows = table_positions(table, TableContext(doc_path="1.pdf", page=1, table_no=1)).positions
    assert _sites(*rows) == [_A, _B]


def _assemble(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rows: list[Position], works=(), machines=()
) -> tuple[Path, list[Position]]:
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    folder = work_dir("t")
    folder.mkdir(parents=True)
    assign_sites([*rows, *works, *machines], {})
    save_positions(folder / "positions.json", PositionList(tender="t", origin="pipeline", positions=rows))
    for name, items in (("works", works), ("machines", machines)):
        text = ",".join(item.model_dump_json() for item in items)
        (folder / f"{name}.json").write_text(f"[{text}]", encoding="utf-8")
    run_assemble("t")
    return folder, load_positions(folder / "result.json").positions


def test_same_positions_of_two_sites_stay_apart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Повторы одного объекта сводятся, а такая же строка другого объекта остаётся."""
    rows = [
        _row(section=_A, table=1),
        _row(section=_B, table=2),
        _row(file="Том Луговая.pdf", page=1),
        _row(file="Том Заречная.pdf", page=1),
    ]
    _, result = _assemble(tmp_path, monkeypatch, rows)
    assert [(p.site, p.quantity, [s.file for s in p.sources]) for p in result] == [
        (_A, 100, ["тч.docx", "Том Луговая.pdf"]),
        (_B, 100, ["тч.docx", "Том Заречная.pdf"]),
    ]


def test_unclear_row_does_not_join_two_sites(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Неясная строка склеивается как раньше, но с одним объектом, и это видно в полном перечне."""
    rows = [
        _row(table=1),
        _row(file="Том Луговая.pdf", page=1, section=_A),
        _row(file="Том Заречная.pdf", page=1, section=_B),
    ]
    folder, result = _assemble(tmp_path, monkeypatch, rows)
    assert [p.site for p in result] == [_A, _B]
    joined = [row for row in load_full_rows(folder) if row.state is State.JOINED]
    assert len(joined) == 1
    assert "Объект той строки не ясен" in joined[0].reason
    assert "тч.docx, таблица 1, строка 1" in joined[0].reason


def test_clear_repeat_has_plain_reason(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [_row(section=_A), _row(section=_B, table=2), _row(file="Том Луговая.pdf", page=1)]
    folder, _ = _assemble(tmp_path, monkeypatch, rows)
    joined = [row.reason for row in load_full_rows(folder) if row.state is State.JOINED]
    assert joined == ["Учтена в строке «Кабель ВВГнг 4х2,5»"]


def test_works_and_machines_have_sites(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Такая же работа на другом объекте не повтор, а на том же — повтор."""
    name = "Прокладка кабеля в траншее"

    def work(file: str, section: str) -> WorkItem:
        return WorkItem(name=name, unit="м", quantity=50, file=file, table=1, row=1, section=section)

    works = [work("1.pdf", _A), work("2.pdf", _B), work("3.pdf", _A)]
    machines = [MachineItem(name="Автокран", quantity=1, file=f"{n}.docx", table=1, row=1, site=s) for n, s in ((4, _A), (5, _B))]
    _, result = _assemble(tmp_path, monkeypatch, [_row(name="Насос")], works, machines)
    found = [p for p in result if p.category is Category.WORK]
    assert [(p.site, "maybe_repeat" in p.flags) for p in found] == [(_A, False), (_B, False), (_A, True)]
    assert [p.site for p in result if p.category is Category.MACHINE] == [_A, _B]


def test_same_file_for_two_sites_is_read_twice(tmp_path: Path) -> None:
    """Одинаковый файл в папках двух объектов — не копия, а рядом в одной папке — копия."""
    raw = tmp_path / "raw"
    document = Document()
    document.add_paragraph("Спецификация оборудования")
    _fill(document, [_HEADER, _CABLE])
    for name in (_A, _B):
        (raw / name).mkdir(parents=True)
        document.save(raw / name / "Спецификация.docx")
    first = (raw / _A / "Спецификация.docx").read_bytes()
    for copy in (raw / _B / "Спецификация.docx", raw / _A / "Спецификация копия.docx"):
        copy.write_bytes(first)
    documents = build_inventory(raw, tmp_path / "work", "t").documents
    kept = [Path(record.path).parent.name for record in documents if record.duplicate_of is None]
    assert sorted(kept) == sorted([_A, _B])


def test_estimate_of_another_site_is_not_a_repeat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Смета одного объекта повторяет ведомость своего объекта, а не чужого."""
    name = "Прокладка кабеля в траншее"
    works = [
        WorkItem(name=name, unit="м", quantity=50, file="1.pdf", table=1, row=1, section=_A),
        WorkItem(name=name, unit="м", quantity=50, file="2.xlsx", row=1, section=_B, code="01-1", kind="монтаж"),
        WorkItem(name=name, unit="м", quantity=50, file="3.xlsx", row=1, section=_A, code="01-1", kind="монтаж"),
    ]
    _, result = _assemble(tmp_path, monkeypatch, [_row(name="Насос")], works)
    found = {p.sources[0].file: "maybe_repeat" in p.flags for p in result if p.category is Category.WORK}
    assert found == {"1.pdf": False, "2.xlsx": False, "3.xlsx": True}


def _captions(*texts: str) -> list[str | None]:
    """Объекты таблиц с такими подписями в тендере, где есть и посторонняя подстанция."""
    return _sites(*(_row(section=text, table=number) for number, text in enumerate((*texts, _B))))[:-1]


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("ПС 110 кВ Полевая 1", "ПС 110 кВ Полевая 2"),
        ("ПС Полевая №1", "ПС Полевая № 2"),
        ("ПС Полевая I", "ПС Полевая II"),
        ("ПС Сосновый бор", "ПС Сосновый лог"),
        ("ПС «Красная горка»", "ПС «Красная поляна»"),
        ("ПС Восточный", "ПС Восточная"),
    ],
)
def test_alike_names_are_different_sites(first: str, second: str) -> None:
    sites = _captions(first, second)
    assert sites == [first, second]
    assert differ(*sites)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("ПС Полевая №1", "подстанции Полевой 1"),
        ("ПС Полевая 1 этап", "ПС Полевая 2 этап"),
        ("ПС Полевая 10 кВ", "ПС Полевая 35 кВ"),
        ("ПС Сосновый бор", "подстанции Соснового бора"),
        ("ПС СОСНОВЫЙ БОР", "ПС Сосновый бор спецификация"),
        ("ПС Восточная", "подстанции Восточной"),
        ("ПС Восточный", "подстанции Восточного"),
        ("ПС Восточный шкаф управления", "ПС Восточный подлежит реконструкции"),
        ("ПС 220/110 кВ Полевая", "ПС 110 кВ Полевая"),
        ("ПС Полевая 1Т", "ПС Полевая 2Т"),
        ("ПС Полевая 1 АТ", "ПС Полевая 2 АТ"),
        ("ПС Полевая 1 СШ", "ПС Полевая 2 СШ"),
        ("ПС Полевая I СШ", "ПС Полевая II СШ"),
        ("ПС Полевая СШ 1", "ПС Полевая СШ 2"),
        ("ПС Полевая ячейка 1", "ПС Полевая ячейка 2"),
        ("ПС ПОЛЕВАЯ 1 ЭТАП", "ПС ПОЛЕВАЯ 2 ЭТАП"),
        ("ПС ПОЛЕВАЯ 1-Я ОЧЕРЕДЬ", "ПС ПОЛЕВАЯ 2-Я ОЧЕРЕДЬ"),
        ("ПС Полевая 1 из 2", "ПС Полевая 2 из 2"),
        ("ПС Восточный склад", "ПС Восточный щит"),
    ],
)
def test_one_site_written_differently(first: str, second: str) -> None:
    rows = [_row(section=first), _row(section=second), _row(section=_B)]
    assert assign_sites(rows, {}) == []
    assert rows[0].site == rows[1].site is not None
    assert rows[0].site_written is None


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("ПС Полевая", "ПС Полевая 1"),
        ("ПС Полевая", "ПС Полевая Новая"),
        ("ПС Красная горка", "ПС Красная поляна"),
        ("ПС 110 кВ Полевая", "ПС 220 кВ Полевая"),
        ("ПС Полевая 1 Шкафы", "ПС Полевая 2 Кабели"),
    ],
)
def test_unsure_names_are_one_site_with_warning(first: str, second: str) -> None:
    rows = [_row(section=first), _row(section=second), _row(section=_B)]
    warnings = assign_sites(rows, {})
    assert rows[0].site == rows[1].site
    written = [row.site_written for row in rows]
    assert written[2] is None and written[0] != written[1]
    assert first.startswith(written[0]) and second.startswith(written[1])
    assert len(warnings) == 1
    assert "сочтены одним объектом" in warnings[0]


def test_names_listed_in_one_line_are_different() -> None:
    """В одной строке перечислены оба: значит, это два объекта, и папки их различают."""
    pairs = (("Полевая", "Полевая Новая"), ("Красная горка", "Красная поляна"), ("Полевая 1", "Полевая 2"))
    for first, second in pairs:
        rows = [_row(file=f"{first}/1.pdf"), _row(file=f"{second}/1.pdf")]
        assert assign_sites(rows, {"тз.docx": f"Реконструкция ПС {first} и ПС {second}"}) == []
        assert [row.site for row in rows] == [f"ПС {first}", f"ПС {second}"]


def test_plain_name_next_to_numbered_is_unclear() -> None:
    assert _captions("ПС Полевая 1", "ПС Полевая 2", "ПС Полевая") == ["ПС Полевая 1", "ПС Полевая 2", None]


def test_numbers_of_files_only_warn() -> None:
    """Номер в имени файла бывает порядковым: объект один, но о номерах сказано."""
    rows = [_row(file="Спецификация ПС Полевая 1.pdf"), _row(file="Спецификация ПС Полевая 2.pdf")]
    assert len(assign_sites(rows, {})) == 1
    assert [row.site for row in rows] == [None, None]


def test_unsure_join_is_explained(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """В тендере один объект, но записан по-разному: склеенная строка говорит об этом."""
    rows = [_row(file="Спец ПС Полевая 1.pdf", page=1), _row(file="Спец ПС Полевая 2.pdf", page=1)]
    folder, result = _assemble(tmp_path, monkeypatch, rows)
    assert len(result) == 1
    joined = [row.reason for row in load_full_rows(folder) if row.state is State.JOINED]
    assert len(joined) == 1
    assert "«ПС Полевая 1»" in joined[0] and "«ПС Полевая 2»" in joined[0]


def test_sites_named_only_in_file_without_tables(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Подстанции названы в техническом задании без таблиц, а папки — только именами."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    raw = tmp_path / "raw"
    for number, name in enumerate(("Полевая", "Овражная")):
        document = Document()
        document.add_paragraph("Спецификация оборудования")
        _fill(document, [_HEADER, _CABLE, ("2", f"Шкаф ШУ-{number}", "шт", "1")])
        (raw / name).mkdir(parents=True)
        document.save(raw / name / "Спецификация.docx")
    task = Document()
    task.add_paragraph("Техническое задание. Реконструкция ПС 110 кВ Полевая и ПС 110 кВ Овражная")
    task.save(raw / "Техническое задание.docx")
    build_inventory(raw, work_dir("t"), "t")
    run_extract("t", None)
    run_assemble("t")
    cables = [p for p in load_positions(work_dir("t") / "result.json").positions if p.name.startswith("Кабель")]
    assert sorted(p.site or "" for p in cables) == ["ПС 110 кВ Овражная", "ПС 110 кВ Полевая"]


def test_split_of_alike_names_is_reported() -> None:
    """Номера стоят только в подписях: объекта два, но это мог быть и номер таблицы."""
    rows = [_row(section="ПС Полевая 1"), _row(section="ПС Полевая 2", table=2)]
    (warning,) = assign_sites(rows, {})
    assert "сочтены разными объектами: ПС Полевая 1, ПС Полевая 2" in warning


@pytest.mark.parametrize(
    ("task", "folders"),
    [
        ("ПС 110 кВ Сосновый бор и ПС 110 кВ Сосновая", ("Сосновый", "Сосновая")),
        ("ПС Красная горка и ПС Красный яр", ("Красная", "Красный яр")),
        ("ПС Полевая-2, ПС Полевая 2", ("Полевая", "Полевая 2")),
        ("ПС Полевая Новая и ПС Полевое", ("Полевая", "Полевое")),
        ("ПС 110 кВ Сосновая-1 и ПС 110 кВ Полевая-1", ("Сосновый бор 1", "Полевая 1")),
    ],
)
def test_folder_shorter_than_name_is_unclear(task: str, folders: tuple[str, str]) -> None:
    """Такой записи в документах нет: объект папки не угадывается, а обработка не падает."""
    rows = [_row(file=f"{folder}/1.pdf") for folder in folders]
    assign_sites(rows, {"тз.docx": f"Реконструкция {task}"})
    assert rows[0].site is None


@pytest.mark.parametrize("task_names", [None, ["Полевая-1", "Полевый-1", "Полевая-2", "Заречная-1"]])
def test_any_mix_of_alike_names_is_read(task_names: list[str] | None) -> None:
    """Обработка не падает; ``task_names`` — в документах названия только с дефисом."""
    names = [
        "Полевая", "Полевое", "Полевой", "Полевая-2", "Полевая 1", "Полевая 2", "Полевая №1", "Полевая Новая",
        "Полевая II", "ПОЛЕВАЯ 1 ЭТАП", "«Полевая Новая»", "Полевый бор", "Полевый лог", "Полевого бора",
        "Полевый бор 1", "Полевая горка", "Полевая горка 1", "«Полевая горка»", "Полевая поляна", "Заречная",
    ]  # fmt: skip
    choice = random.Random(1)
    for _ in range(1500):
        few = choice.sample(names, choice.randint(2, 6))
        rows = []
        for number in range(choice.randint(2, 6)):
            folder, title = choice.choice(few), choice.choice(few)
            prefix = "" if task_names else choice.choice(("", "ПС "))
            section = None if task_names else choice.choice((None, f"ПС {choice.choice(few)}", choice.choice(few)))
            rows.append(_row(file=f"{prefix}{folder}/{title}.pdf", section=section, page=number * 5 + 1))
        heads = {"тз.docx": " и ".join(f"ПС {name}" for name in choice.sample(task_names or few, 2))}
        assign_sites(rows, heads)
        shown = {row.site for row in rows if row.site}
        assert all(differ(one, other) for one in shown for other in shown if one != other)
