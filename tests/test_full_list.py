"""Полный перечень: ни одна прочитанная строка не пропадает, у каждой указана причина."""

from __future__ import annotations

from pathlib import Path

import pytest

from tender.assemble.pipeline import run_assemble
from tender.config import work_dir
from tender.edits import AddedPosition, Edits, RowEdit, delete_rows, open_edits, save_edits, set_row
from tender.extract.base import LeftRow, Leftovers
from tender.full_list import FullRow, State, full_positions, full_rows, left_position, load_full_rows
from tender.leftovers import LEFTOVERS_NAME, sort_leftovers
from tender.schema import (
    Category,
    NodeDetail,
    Position,
    PositionList,
    RejectedPosition,
    SourceRef,
    save_positions,
)


def _row(name: str, quantity: float | None = 1.0, row: int = 1, file: str = "а.pdf", **fields) -> Position:
    source = SourceRef(file=file, page=1, table=1, row=row)
    return Position(**{"name": name, "quantity": quantity, "unit": "шт", "sources": [source], **fields})


def _states(rows: list[FullRow]) -> dict[str, tuple[State, str]]:
    return {row.position.name: (row.state, row.reason) for row in rows}


def test_listed_row_has_no_reason() -> None:
    """Строка перечня стоит одна, без повтора прочитанной."""
    pump = _row("Насос")
    rows = full_rows([pump], [pump.model_copy(update={"category": Category.EQUIPMENT})], [], [])
    assert _states(rows) == {"Насос": (State.LISTED, "")}


def test_joined_row_names_its_holder_and_other_quantity() -> None:
    """Повтор из другого документа показан отдельно и ведёт к строке перечня."""
    main, twin = _row("Насос дренажный", 2.0), _row("Насос дренажн.", 3.0, file="б.pdf")
    merged = main.model_copy(update={"sources": [*main.sources, *twin.sources]})
    rows = full_rows([main, twin], [merged], [], [])
    assert _states(rows)["Насос дренажн."] == (
        State.JOINED,
        "Учтена в строке «Насос дренажный», там 2 шт",
    )


def test_rejected_node_part_and_lost_rows_have_reasons() -> None:
    """Отсеянная, деталь узла и пропавшая без следа строки видны с причиной."""
    heading, part, lost = _row("Материалы", None), _row("Уголок", row=2), _row("Скоба", row=3)
    rows = full_rows(
        [heading, part, lost],
        [],
        [RejectedPosition(position=heading, reason="строка-группа")],
        [NodeDetail(node="Опора", count=2, position=part)],
    )
    states = _states(rows)
    assert states["Материалы"] == (State.DROPPED, "Строка-группа")
    assert states["Уголок"][0] is State.JOINED and "«Опора»" in states["Уголок"][1]
    assert states["Скоба"][0] is State.DROPPED and "Пропала" in states["Скоба"][1]


def test_several_positions_of_one_cell_are_told_apart() -> None:
    """Из одной ячейки вышли две позиции: отсеяна только одна из них."""
    bolt, nut = _row("Болт М8"), _row("Гайка М8")
    rows = full_rows([bolt, nut], [nut], [RejectedPosition(position=bolt, reason="отходы")], [])
    assert _states(rows) == {"Болт М8": (State.DROPPED, "Отходы"), "Гайка М8": (State.LISTED, "")}


def test_job_is_shown_once() -> None:
    """Строка, ставшая работой, не повторяется, а соседняя из той же ячейки не прячется за ней."""
    laying, cable = _row("Прокладка кабеля"), _row("Лента сигнальная")
    job = laying.model_copy(update={"category": Category.WORK, "group": "Строительные"})
    rows = full_rows([laying, cable], [job], [], [])
    assert _states(rows)["Прокладка кабеля"] == (State.JOB, "")
    assert _states(rows)["Лента сигнальная"][0] is State.DROPPED
    assert len(rows) == 2


COMMON = "Ремонт линии на объекте"


def _common(text: str, row: int, **fields) -> Position:
    """Строка таблицы, где первая ячейка общая на все строки и попала в название."""
    position = _row(COMMON, None, row=row, unit=None, **fields)
    position.sources[0].snippet = f"{COMMON} | {text}"
    return position


@pytest.mark.parametrize("category", [Category.WORK, Category.MACHINE])
def test_rows_folded_under_common_name_are_shown_with_their_text(category: Category) -> None:
    """Разные работы или машины с общим названием видны все, своим текстом и с причиной."""
    first, dig, tidy = _common("Подготовка", 1), _common("Траншея | м3 | 21", 2), _common("Уборка", 3)
    job = first.model_copy(
        update={"category": category, "sources": [p.sources[0] for p in (first, dig, tidy)]}
    )
    for read in ([first, dig, tidy], []):
        rows = full_rows(read, [job], [], [])
        assert [row.position.name for row in rows] == [COMMON, "Траншея", "Уборка"]
        assert (rows[1].position.quantity, rows[1].position.unit) == (21, "м3")
        assert [row.state for row in rows] == [State.JOB, State.JOINED, State.JOINED]
        assert "Подготовка" in rows[0].reason and all(COMMON in row.reason for row in rows[1:])
        assert [row.position.sources[0].row for row in rows] == [1, 2, 3]


def test_cut_text_gives_no_quantity() -> None:
    """Текст строки хранится обрезанным: число на обрыве не выдаётся за количество."""
    first, cut = _common("Подготовка", 1), _common("Траншея", 2)
    cut.sources[0].snippet = f"{COMMON} | {'Траншея ' * 40}"[:293] + "| м3 | 75"[:7]
    assert len(cut.sources[0].snippet) == 300
    job = first.model_copy(update={"category": Category.WORK, "sources": [*first.sources, *cut.sources]})
    assert full_rows([first, cut], [job], [], [])[1].position.quantity is None


def test_supplies_with_common_name_keep_their_text() -> None:
    """Материал, объединённый по общему названию, показан с текстом своей строки."""
    first, second = _common("Муфта", 1), _common("Лента", 2)
    merged = first.model_copy(
        update={"category": Category.MATERIAL, "sources": [*first.sources, *second.sources]}
    )
    rows = full_rows([first, second], [merged], [], [])
    assert [row.state for row in rows] == [State.LISTED, State.JOINED]
    assert rows[1].reason.endswith("Текст этой: Лента")


def test_every_result_row_is_kept() -> None:
    """Строка перечня, для которой не нашлось прочитанной, всё равно здесь."""
    assert [row.state for row in full_rows([], [_row("Насос")], [], [])] == [State.LISTED]


def test_rows_follow_documents() -> None:
    """Порядок как в документах, строка без таблицы стоит в конце своего листа."""
    left = Leftovers(rows=[LeftRow(text="Скоба | шт. | 4", reason="таблица не прочитана", file="а.pdf", page=1)])
    first, second, other = _row("Первая"), _row("Вторая", row=2), _row("Чужая", file="б.pdf")
    rows = full_rows([first, second, other], [first, other, second], [], [], sort_leftovers(left, []))
    assert [row.position.name for row in rows] == ["Первая", "Вторая", "Скоба", "Чужая"]
    assert rows[2].state is State.UNREAD and rows[2].reason == "Таблица не прочитана"


@pytest.mark.parametrize(
    ("text", "name", "quantity", "unit"),
    [
        ("7 | Петля дверная | шт. | 2", "Петля дверная", 2, "шт"),
        ("Кабель силовой | ВВГ 3х2,5 | м | 1 200 | запас", "Кабель силовой ВВГ 3х2,5", 1200, "м"),
        ("Щит | 4 | шт.", "Щит", 4, "шт"),
        ("Краска | м2 / кг | - / 19", "Краска", 19, "кг"),
        ("Без количества | по проекту", "Без количества по проекту", None, None),
    ],
)
def test_left_position(text: str, name: str, quantity: float | None, unit: str | None) -> None:
    """Из неразобранной строки берутся название, количество и единица."""
    position = left_position(LeftRow(text=text, reason="", file="а.pdf", page=3))
    assert (position.name, position.quantity, position.unit) == (name, quantity, unit)
    assert position.sources[0].page == 3 and position.sources[0].snippet == text


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Тендер, собранный настоящей сборкой."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    folder = work_dir("t")
    folder.mkdir(parents=True)
    read = [
        _row("Насос дренажный", 2.0),
        _row("Насос дренажный", 2.0, file="б.pdf"),
        _row("Материалы", None, row=2, unit=None),
        _row("Монтаж насоса", row=3),
        _row("Итого", 5.0, row=4),
    ]
    save_positions(folder / "positions.json", PositionList(tender="t", origin="pipeline", positions=read))
    (folder / LEFTOVERS_NAME).write_text(
        Leftovers(rows=[LeftRow(text="Скоба | шт. | 4", reason="х", file="а.pdf", page=1)]).model_dump_json(),
        encoding="utf-8",
    )
    run_assemble("t")
    return folder


def test_whole_assembly_loses_nothing(work: Path) -> None:
    """После сборки каждая прочитанная строка на месте и ни одна не пропала без причины."""
    rows = load_full_rows(work)
    assert [(row.position.name, row.state) for row in rows] == [
        ("Насос дренажный", State.LISTED),
        ("Материалы", State.DROPPED),
        ("Монтаж насоса", State.JOB),
        ("Итого", State.DROPPED),
        ("Скоба", State.UNREAD),
        ("Насос дренажный", State.JOINED),
    ]
    assert not any("Пропала" in row.reason for row in rows)
    assert not any(position.category is Category.WORK for position in full_positions(rows))


def test_edits_are_seen(work: Path) -> None:
    """Правка, удаление, возврат и новая строка видны и здесь."""
    positions, edits, _ = open_edits(work)
    number = next(i for i, p in enumerate(positions) if p.name == "Насос дренажный")
    total = next(row.position for row in load_full_rows(work) if row.position.name == "Итого")
    edits = set_row(edits, number, positions[number], after=positions[number].model_copy(update={"name": "Насос"}))
    edits.added = [AddedPosition.of(total, origin=total), AddedPosition(name="Люк", quantity=1)]
    save_edits(work / "edits.json", edits)
    states = _states(load_full_rows(work))
    assert states["Насос"][0] is states["Итого"][0] is states["Люк"][0] is State.LISTED
    assert "«Насос»" in states["Насос дренажный"][1]

    positions, edits, _ = open_edits(work)
    save_edits(work / "edits.json", delete_rows(edits, positions, [number], []))
    states = [(row.position.name, row.reason) for row in load_full_rows(work)]
    assert ("Насос дренажный", "Удалена вами") in states
    assert any("удалили вы" in reason for _, reason in states)


def test_deleted_added_rows_stay_visible() -> None:
    """Дописанная или возвращённая и снова удалённая строка видна один раз как удалённая."""
    total = _row("Итого")
    edits = Edits(
        base="", added=[AddedPosition.of(total, origin=total), AddedPosition(name="Люк", quantity=1)]
    )
    for item in edits.added:
        item.deleted = True
    rows = full_rows([total], [], [RejectedPosition(position=total, reason="итоговая строка")], [], None, edits)
    assert _states(rows) == dict.fromkeys(["Итого", "Люк"], (State.DROPPED, "Удалена вами"))
    assert len(rows) == 2


def test_folded_works_after_real_assembly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Настоящая сборка складывает такие работы в одну, а на странице стоят все."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    folder = work_dir("t")
    folder.mkdir(parents=True)
    read = [_common(text, row) for row, text in enumerate(("Подготовка", "Траншея", "Уборка"), start=1)]
    for position in read:
        position.section = "Ведомость ремонтных работ"
    save_positions(folder / "positions.json", PositionList(tender="t", origin="pipeline", positions=read))
    run_assemble("t")
    assert len(open_edits(folder)[0]) == 1
    rows = load_full_rows(folder)
    assert [row.position.sources[0].row for row in rows] == [1, 2, 3]


def test_origin_names_rows_that_can_return() -> None:
    """Номер есть только у отсеянных и удалённых строк: у остальных возвращать нечего."""
    result = [Position(name="Насос", quantity=1), Position(name="Лоток", quantity=2)]
    rejected = [RejectedPosition(position=Position(name=name, quantity=3), reason="работа") for name in ("Итого", "Щит")]
    edits = Edits(
        base="b",
        rows=[RowEdit(index=1, before=result[1], deleted=True)],
        added=[
            AddedPosition.of(rejected[0].position, origin=rejected[0].position),
            AddedPosition(name="Своя", deleted=True),
        ],
    )
    rows = full_rows([], result, rejected, [], None, edits)
    assert {row.position.name: row.origin for row in rows} == {
        "Насос": None, "Лоток": ("edit", 1), "Итого": None, "Щит": ("file", 1), "Своя": ("added", 1),
    }
