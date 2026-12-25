"""Раскладка строк на поставку, работы и машины (придуманные строки)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tender.assemble.cleanup import clean_positions
from tender.assemble.pipeline import run_assemble
from tender.assemble.works import JobSplit, job_list, split_jobs
from tender.assemble.works_llm import KindItem, KindResponse, ask_kinds
from tender.config import work_dir
from tender.evaluate import evaluate
from tender.extract.base import MachineItem, WorkItem
from tender.llm.client import LLMUnavailable
from tender.review import needs_check
from tender.schema import KIND_LLM, MAYBE_REPEAT, Category, Position, PositionList, SourceRef, save_positions


def _row(name: str, quantity: float | None = 1, unit: str | None = "шт", file: str = "a.pdf", **extra) -> Position:
    return Position(name=name, quantity=quantity, unit=unit, sources=[SourceRef(file=file, page=1, table=1)], **extra)


def _split(*rows: Position, section: str | None = None) -> JobSplit:
    if section is not None:
        rows = tuple(row.model_copy(update={"section": section}) for row in rows)
    return split_jobs(*clean_positions(list(rows)))


def _names(rows: list[Position]) -> list[str]:
    return [row.name for row in rows]


def test_no_row_is_lost() -> None:
    """Каждая строка лежит в поставке, в работах или среди отброшенных."""
    rows = [_row("Полка"), _row("Монтаж полки"), _row("Измерение тока"), _row("Итого", None, None)]
    split = _split(*rows)
    found = _names(split.supply) + _names(split.jobs) + [item.position.name for item in split.rejected]
    assert sorted(found) == sorted(_names(rows))
    assert _names(split.supply) == ["Полка"]


def test_heading_in_table_sets_kind() -> None:
    """Под заголовком «Демонтажные работы» изделие значит его демонтаж."""
    split = _split(_row("Демонтажные работы", None, None), _row("Полка старая"))
    assert [(job.name, job.group) for job in split.jobs] == [("Полка старая", "Демонтаж")]


def test_work_with_material_is_in_both_parts() -> None:
    """Работа, в которой назван материал, остаётся и в материалах: книга считает его там."""
    split = _split(_row("Устройство песчаной подушки", 3, "м3"))
    assert _names(split.supply) == _names(split.jobs) == ["Устройство песчаной подушки"]
    assert "осталась и в материалах" in split.jobs[0].note


def test_supply_heading_ends_the_works() -> None:
    """Под «Спецификация материалов» внутри ведомости работ идут материалы, а не работы."""
    split = _split(
        _row("Демонтажные работы", None, None),
        _row("Плитка старая", 5, "м2"),
        _row("Спецификация материалов на отделку", None, None),
        _row("Стяжка из раствора М100", 2, "м3"),
        section="Ведомость объемов работ",
    )
    assert _names(split.jobs) == ["Плитка старая"]
    assert _names(split.supply) == ["Стяжка из раствора М100"] and not split.unclear
    # Заголовок не пропадает: он виден среди строк, не вошедших в перечень.
    assert "Спецификация материалов на отделку" in [item.position.name for item in split.rejected]


@pytest.mark.parametrize(
    ("group", "section", "asked"),
    [
        ("Полы. Ведомость работ и материалов", "Ведомость объемов работ по подготовке", False),
        (None, "Перечень оборудования", False),
        ("Раздел 1", "Спецификация оборудования", False),
        ("Раздел 1", "Ведомость объемов работ по подготовке", True),
        ("Отделочные работы", "Спецификация оборудования", True),
        (None, None, True),
    ],
)
def test_supply_table_is_not_asked(group: str | None, section: str | None, asked: bool) -> None:
    """Вид строки решает ближайшая подпись: в таблице поставки модель не спрашивается."""
    split = _split(_row("Окожушивание сталью", 5, "м2", group=group, section=section))
    assert _names(split.supply) == ["Окожушивание сталью"]
    assert bool(split.unclear) is asked


def test_repeats_are_marked_not_removed() -> None:
    """Похожая работа из другого документа помечается, внутри документа — нет."""
    works = [
        WorkItem(name="Монтаж полки навесной", unit="шт", quantity=2, file="a.pdf"),
        WorkItem(name="Монтаж полки навесной", unit="шт", quantity=2, file="a.pdf"),
        WorkItem(name="Монтаж навесной полки", unit="шт", quantity=3, file="b.docx"),
    ]
    jobs = job_list([], works, [], [])
    assert [MAYBE_REPEAT in job.flags for job in jobs] == [False, False, True]
    assert "a.pdf" in jobs[2].note


def test_job_list_has_all_sources() -> None:
    """В перечень попадают ведомости работ, машины и демонтируемое оборудование."""
    jobs = job_list(
        [], [WorkItem(name="Окраска стен", file="a.pdf")], [MachineItem(name="Кран", quantity=1, file="a.pdf")], [_row("Щит старый")]
    )
    assert [(job.name, job.category) for job in jobs] == [
        ("Окраска стен", Category.WORK),
        ("Щит старый", Category.WORK),
        ("Кран", Category.MACHINE),
    ]


class _Model:
    def __init__(self, kinds: dict[str, str] | None) -> None:
        self.kinds = kinds
        self.asked: list[str] = []

    def extract_json(self, system, user, schema, model_cls):
        if self.kinds is None:
            raise LLMUnavailable("нет связи")
        self.asked += user.splitlines()
        items = []
        for line in user.splitlines():
            number, _, text = line.partition(". ")
            for name, kind in self.kinds.items():
                if text.startswith(name):
                    items.append(KindItem(id=int(number), kind=kind))
        return KindResponse(items=items)


def test_model_moves_only_unclear_rows() -> None:
    """Модель видит только спорные строки, перекладывает работу и ставит пометку."""
    split = _split(_row("Полка"), _row("Просеивание золы"), _row("Пропитывание досок"))
    model = _Model({"Просеивание золы": "work"})
    ask_kinds(split, model, [])
    assert len(model.asked) == 2
    assert _names(split.supply) == ["Полка", "Пропитывание досок"]
    assert _names(split.jobs) == ["Просеивание золы"]
    assert split.jobs[0].flags == [KIND_LLM]


def test_silent_model_changes_nothing() -> None:
    """Без ответа модели строки остаются на месте, а в отчёте есть предупреждение."""
    split = _split(_row("Просеивание золы"))
    warnings: list[str] = []
    ask_kinds(split, _Model(None), warnings)
    assert _names(split.supply) == ["Просеивание золы"]
    assert len(warnings) == 1


def test_evaluate_ignores_jobs() -> None:
    """Работы и машины не считаются лишними строками при сверке с книгой."""
    gold = PositionList(tender="t", origin="gold", positions=[_row("Полка")])
    jobs = [_row("Окраска", category=Category.WORK), _row("Кран", category=Category.MACHINE)]
    pred = PositionList(tender="t", origin="pipeline", positions=[_row("Полка"), *jobs])
    alone = PositionList(tender="t", origin="pipeline", positions=[_row("Полка")])
    assert evaluate(gold, pred) == evaluate(gold, alone)


def test_pipeline_writes_all_parts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """В ``result.json`` сначала поставка, затем работы и машины."""
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    folder = work_dir("t")
    folder.mkdir(parents=True)
    rows = [_row("Монтаж полки"), _row("Полка")]
    save_positions(folder / "positions.json", PositionList(tender="t", origin="pipeline", positions=rows))
    machine = MachineItem(name="Кран", quantity=1, file="a.pdf").model_dump(mode="json")
    (folder / "machines.json").write_text(json.dumps([machine]), encoding="utf-8")
    summary = run_assemble("t")
    saved = json.loads((folder / "result.json").read_text(encoding="utf-8"))["positions"]
    assert [(row["name"], row["category"]) for row in saved] == [
        ("Полка", "material"),
        ("Монтаж полки", "work"),
        ("Кран", "machine"),
    ]
    assert (summary.positions, summary.works, summary.machines) == (1, 1, 1)


def test_unmatched_quantities_ask_for_check() -> None:
    """Работа, у которой не сошлись числа с названиями, просит проверки и показывает числа."""
    job = job_list([], [WorkItem(name="Прокладка шнура", unit="м", mixed="80 / 632", file="a.docx")], [], [])[0]
    assert job.quantity is None
    assert needs_check(job)
    assert "80 / 632" in job.note


def test_goods_named_like_work_stay_in_supply() -> None:
    """Без модели сомнительная строка остаётся поставкой."""
    split = _split(_row("Сборка ЯЩ-10"), _row("Маркировка кабельная"))
    assert len(split.supply) == len(split.unclear) == 2
    assert split.jobs == []
