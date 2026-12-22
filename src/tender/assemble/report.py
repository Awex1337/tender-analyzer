"""Сборка текстового отчёта о сборке перечня (только в памяти, без записи на диск)."""

from __future__ import annotations

from collections import Counter

from tender.schema import Category, Position, RejectedPosition

_EMPTY = "Нет."


def _cell(value: object) -> str:
    """Экранировать значение для ячейки Markdown-таблицы."""
    text = "" if value is None else str(value)
    return text.replace("|", "\\|").replace("\n", " ").replace("\r", " ")


def _quantity(value: float | None) -> str:
    """Форматировать количество; ``None`` даёт пустую ячейку."""
    return "" if value is None else f"{value:g}"


def _table(header: list[str], rows: list[list[str]]) -> list[str]:
    """Markdown-таблицу; при отсутствии строк — единственная строка «Нет.»."""
    if not rows:
        return [_EMPTY]
    lines = ["| " + " | ".join(header) + " |", "|" + "|".join(["---"] * len(header)) + "|"]
    lines.extend("| " + " | ".join(row) + " |" for row in rows)
    return lines


def assemble_report(
    slug: str,
    steps: list[tuple[str, int]],
    rejected: list[RejectedPosition],
    conflicts: list[Position],
    llm_positions: list[Position],
    warnings: list[str],
) -> str:
    """Собрать отчёт в Markdown и вернуть его текст."""
    lines: list[str] = [f"# Сборка перечня: {slug}", ""]

    lines.append("## Шаги сборки")
    lines.extend(
        _table(
            ["Шаг", "Количество"],
            [[_cell(name), _cell(str(count))] for name, count in steps],
        )
    )
    lines.append("")

    lines.append("## Отклонено")
    counts = Counter(item.reason for item in rejected)
    ordered = sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))
    lines.extend(
        _table(
            ["Причина", "Позиций"],
            [[_cell(reason), _cell(str(count))] for reason, count in ordered],
        )
    )
    lines.append("")

    lines.append("## Расхождения количеств")
    conflict_rows = [
        [
            _cell(p.name),
            _quantity(p.quantity),
            _cell(p.unit),
            _cell("; ".join(f"{file}: {qty}" for file, qty in p.quantity_by_source.items())),
        ]
        for p in conflicts
    ]
    lines.extend(_table(["Наименование", "Количество", "Ед.", "По документам"], conflict_rows))
    lines.append("")

    lines.append("## Категории, определённые моделью")
    if llm_positions:
        lines.extend(
            f"- {_cell(p.name)} — {'оборудование' if p.category == Category.EQUIPMENT else 'материал'}"
            for p in llm_positions
        )
    else:
        lines.append(_EMPTY)
    lines.append("")

    lines.append("## Предупреждения")
    lines.extend(f"- {_cell(w)}" for w in warnings) if warnings else lines.append(_EMPTY)

    return "\n".join(lines) + "\n"
