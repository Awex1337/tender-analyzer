"""Строки сохранённого сравнения. Соответствия берём только из отчёта."""

from tender.book_analysis import BookAnalysis, BookRow
from tender.book_comparison import Change
from tender.folder_import import BookPair
from tender.review import name_with_mark


def _quantity(row: BookRow) -> str:
    q = row.position.quantity
    if q is None:
        return "Неизвестно"
    return str(q).removesuffix(".0").replace(".", ",")


def details(row: BookRow) -> str:
    p = row.position
    info = p.sources[0].gold_quantity
    parts = []
    if info and (info.warning or info.data_type in {"s", "f"}):
        parts.append(f"{info.cell} — {info.raw or 'пусто'}")
        if info.warning:
            parts.append(info.warning)
    if p.customer_supplied:
        parts.append("Поставка заказчика")
    if p.note:
        parts.append(p.note)
    parts.extend(f"{title or letter} — {value}" for letter, title, _, value in (*row.extra, *row.parameters))
    return " · ".join(parts)


def comparison_rows(
    pair: BookPair, first: BookAnalysis, second: BookAnalysis, only_changes: bool,
) -> list[dict[str, str]]:
    tables = [{r.position.sources[0].row: r for r in b.rows} for b in (first, second)]
    labels = {
        Change.MISSING: f"Есть только в «{pair.left}»",
        Change.ADDED: f"Есть только в «{pair.right}»",
    }
    rows = []

    def add(a: int | None, b: int | None, changes: tuple[Change, ...]) -> None:
        p = (tables[0][a] if a is not None else tables[1][b]).position
        row = {"Наименование": name_with_mark(p)}
        units = []
        for book, table, n in zip((first, second), tables, (a, b)):
            if n is None:
                row[str(book.path)] = ("Нет пары" if Change.AMBIGUOUS in changes else "Отсутствует")
                continue
            item = table[n]
            source = item.position.sources[0]
            unit = item.position.unit_raw or "не указана"
            units.append(unit)
            row[str(book.path)] = _quantity(item)
            row[f"Источник · {book.path}"] = f"{source.sheet}, строка {n}"
            row[f"Подробности · {book.path}"] = details(item)
        row["Единица"] = " → ".join(dict.fromkeys(units))
        row["Сравнение"] = ", ".join(labels.get(c, c.value) for c in changes) or "Совпадает"
        row["Объект"] = p.site_written or p.site or ""
        row["Группа / раздел"] = " · ".join(filter(None, (p.group, p.section)))
        rows.append(row)

    for diff in pair.differences:
        if len(diff.left) == len(diff.right) == 1:
            add(diff.left[0], diff.right[0], diff.changes)
        else:
            for n in diff.left:
                add(n, None, diff.changes)
            for n in diff.right:
                add(None, n, diff.changes)
    if not only_changes:
        for a, b in pair.matches:
            add(a, b, ())
    columns = [
        "Наименование", "Единица", str(first.path), str(second.path), "Сравнение",
        "Объект", "Группа / раздел", f"Источник · {first.path}", f"Источник · {second.path}",
        f"Подробности · {first.path}", f"Подробности · {second.path}",
    ]
    used = [c for c in columns if any(row.get(c) for row in rows)]
    return [{c: row.get(c, "") for c in used} for row in rows]
