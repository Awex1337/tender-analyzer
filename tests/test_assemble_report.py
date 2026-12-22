"""Тесты модуля ``tender.assemble.report``."""

from __future__ import annotations

from tender.assemble.report import assemble_report
from tender.schema import Category, Position, RejectedPosition, SourceRef


def _pos(name: str, **kwargs: object) -> Position:
    return Position(name=name, **kwargs)  # type: ignore[arg-type]


def test_all_sections_present_in_order() -> None:
    """Все разделы отчёта присутствуют и идут в заданном порядке."""
    text = assemble_report(
        "tender-1",
        [("извлечение", 3), ("сверка", 2)],
        [RejectedPosition(position=_pos("Болт"), reason="нет количества")],
        [_pos("Кабель", quantity=10.0, unit="м")],
        [_pos("Балка", category=Category.EQUIPMENT)],
        ["предупреждение"],
    )
    headings = [
        "# Сборка перечня: tender-1",
        "## Шаги сборки",
        "## Отклонено",
        "## Расхождения количеств",
        "## Категории, определённые моделью",
        "## Предупреждения",
    ]
    positions = [text.index(h) for h in headings]
    assert positions == sorted(positions)
    assert text.endswith("\n")
    assert not text.endswith("\n\n")


def test_steps_rows_in_given_order() -> None:
    """Таблица шагов содержит по строке на шаг в исходном порядке."""
    text = assemble_report("t", [("первый", 1), ("второй", 42)], [], [], [], [])
    assert "| Шаг | Количество |" in text
    assert "| первый | 1 |" in text
    assert "| второй | 42 |" in text
    assert text.index("| первый | 1 |") < text.index("| второй | 42 |")


def test_rejected_counts_and_order() -> None:
    """Подсчёт по причинам: сначала большие количества, при равенстве — по алфавиту."""
    rejected = [
        RejectedPosition(position=_pos("a"), reason="дубль"),
        RejectedPosition(position=_pos("b"), reason="дубль"),
        RejectedPosition(position=_pos("c"), reason="дубль"),
        RejectedPosition(position=_pos("d"), reason="абетка"),
        RejectedPosition(position=_pos("e"), reason="яя"),
    ]
    text = assemble_report("t", [], rejected, [], [], [])
    assert "| Причина | Позиций |" in text
    assert "| дубль | 3 |" in text
    assert "| абетка | 1 |" in text
    assert "| яя | 1 |" in text
    assert text.index("| дубль | 3 |") < text.index("| абетка | 1 |")
    assert text.index("| абетка | 1 |") < text.index("| яя | 1 |")


def test_conflict_row_with_quantity_by_source() -> None:
    """Строка расхождения: наименование, количество, ед. и источники количеств."""
    conflict = _pos(
        "Кабель силовой",
        quantity=760.0,
        unit="м",
        sources=[SourceRef(file="ТЧ.docx")],
        quantity_by_source={"ТЧ.docx": "760 м", "ВОР.xlsx": "750 м"},
    )
    text = assemble_report("t", [], [], [conflict], [], [])
    assert "| Наименование | Количество | Ед. | По документам |" in text
    assert "| Кабель силовой | 760 | м | ТЧ.docx: 760 м; ВОР.xlsx: 750 м |" in text


def test_both_categories() -> None:
    """Оборудование и материал помечены соответствующими подписями."""
    positions = [
        _pos("Балка", category=Category.EQUIPMENT),
        _pos("Краска", category=Category.MATERIAL),
    ]
    text = assemble_report("t", [], [], [], positions, [])
    assert "- Балка — оборудование" in text
    assert "- Краска — материал" in text


def test_empty_inputs_give_nothing_lines() -> None:
    """Пустые входные данные дают «Нет.» в четырёх разделах."""
    text = assemble_report("t", [], [], [], [], [])
    assert text.count("Нет.") == 4
    for heading in (
        "## Шаги сборки",
        "## Отклонено",
        "## Расхождения количеств",
        "## Категории, определённые моделью",
        "## Предупреждения",
    ):
        section = text.split(heading, 1)[1]
        assert "Нет." in section.split("\n\n")[0]


def test_pipe_is_escaped() -> None:
    """Символ ``|`` в ячейках экранируется, переводы строк заменяются пробелом."""
    rejected = [RejectedPosition(position=_pos("a|b"), reason="причина|1")]
    conflict = _pos(
        "Кабель|1",
        quantity=1.0,
        unit="м|2",
        quantity_by_source={"ТЧ.docx": "1 м", "ВОР.xlsx": "2 м"},
    )
    text = assemble_report(
        "t",
        [("шаг|1", 2)],
        rejected,
        [conflict],
        [_pos("Балка|3", category=Category.EQUIPMENT)],
        ["предупреждение|1"],
    )
    assert "| шаг\\|1 | 2 |" in text
    assert "| причина\\|1 | 1 |" in text
    assert "| Кабель\\|1 | 1 | м\\|2 | ТЧ.docx: 1 м; ВОР.xlsx: 2 м |" in text
    assert "- Балка\\|3 — оборудование" in text
    assert "- предупреждение\\|1" in text
