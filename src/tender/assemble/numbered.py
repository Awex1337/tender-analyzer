"""Развёртка нескольких нумерованных позиций в одной полосе PDF."""

import re

from tender.schema import Position, QTY_MIXED

_MARK = re.compile(
    r"[а-яА-ЯёЁA-Za-z0-9()]+(?:-[а-яА-Яa-zA-Z]+)*\s+\d+[хx×]\d+(?:[.,]\d+)?"
)
_START = re.compile(
    r" (?=(?:Предохранитель ножевого типа|Патч-корд оптический|Планка оптических|Сплайс кассета|Экранированный патч-корд)\b)"
)


def expand(p: Position) -> list[Position]:
    if (
        QTY_MIXED not in p.flags
        or p.quantity is not None
        or len(p.sources) != 1
        or p.qty_conflict
        or not p.note
        or not p.sources[0].page
    ):
        return [p]
    cells = (p.sources[0].snippet or "").split("|")
    ids = cells[0].split()
    qty, _, tail = p.note.partition(";")
    values = [s.strip().replace(",", ".") for s in qty.split("/")]
    n = len(ids)
    if (
        n < 2
        or len(values) != n
        or not all(re.fullmatch(r"\d+(?:\.\d+)?", s) for s in values)
        or not all(re.fullmatch(r"\d+(?:\.\d+)?\.?", i) for i in ids)
    ):
        return [p]
    if any(float(v) <= 0 or len(v) > 20 for v in values) or any(
        len(i) > 18 for i in ids
    ):
        return [p]
    # Короткий фрагмент может оборваться на колонке марки.
    if len(cells) >= 5 and qty.strip() in [c.strip() for c in cells]:
        units = (
            cells[[c.strip() for c in cells].index(qty.strip()) - 1]
            .replace(".", "")
            .split()
        )
        if units != [p.unit] * n:
            return [p]
    prefix = [i.rstrip(".").rpartition(".") for i in ids]
    if len({a for a, _, _ in prefix}) != 1 or any(
        int(t[2]) != int(prefix[0][2]) + k for k, t in enumerate(prefix)
    ):
        return [p]
    if p.unit == "м" and p.mark and p.name.startswith(("Кабель ", "Провод ")):
        text = re.sub(r"-\s+", "-", p.mark)
        marks = _MARK.findall(text)
        if len(marks) != n or " ".join(marks) != text:
            return [p]
        names = [p.name] * n
    elif (
        p.unit == "шт"
        and not p.mark
        and p.name.startswith(("Трехполюсный предохранитель ", "Медиаконвертер "))
    ):
        names = _START.split(p.name)
        if len(names) != n:
            return [p]
        marks = [None] * n
    else:
        return [p]
    common = tail.strip() if "шкаф" in tail.lower() else ""
    return [
        p.model_copy(
            deep=True,
            update=dict(
                name=name,
                mark=mark,
                quantity=float(value),
                flags=[f for f in p.flags if f != QTY_MIXED],
                note=f"Поз. {idx} {common}".strip(),
            ),
        )
        for idx, name, mark, value in zip(ids, names, marks, values)
    ]


def _role(source):
    code = source.sheet_code or ""
    if re.search(r"-ИОС\d", code):
        return "spec"
    if re.search(r"-(ПЗ|ПОС)\.", code):
        return "copy"
    return None


def partition(source):
    """Отдельные спецификации не сливаются по сходству. Копия требует совпадения всей полосы."""
    from tender.assemble.cleanup import clean_positions

    groups = {}
    isolated = []
    used = set()
    for i, p in enumerate(source):
        children = expand(p)
        if len(children) == 1 or not _role(p.sources[0]):
            continue
        clean, rejected = clean_positions(children)
        if rejected or any("not_in_supply" in x.flags for x in clean):
            continue
        key = (
            p.name,
            p.mark,
            p.unit,
            p.note,
            p.customer_supplied,
            p.gost,
            p.characteristics,
        )
        groups.setdefault(key, []).append((i, p, clean))
    for rows in groups.values():
        specs = [r for r in rows if _role(r[1].sources[0]) == "spec"]
        if len(specs) != 1:
            continue
        i, parent, children = specs[0]
        if len({r[1].sources[0].file for r in rows}) != len(rows):
            continue
        if any(
            p.section != parent.section
            and (p.section or "шкаф" not in parent.note.lower())
            for _, p, _ in rows
        ):
            continue
        used.update(k for k, _, _ in rows)
        for child in children:
            child.sources.extend(p.sources[0] for k, p, _ in rows if i != k)
            child.quantity_by_source = {
                s.file: f"{child.quantity:g} {child.unit}" for s in child.sources
            }
            child.note = f"{child.note}. Исходная группа — {parent.note}"
            if child.mark and child.unit == "м":
                child.note += ". Сверить исполнение и напряжение по документу"
        isolated.append(children)
    return [p for i, p in enumerate(source) if i not in used], isolated


def restore(result, blocks):
    """Сопоставить разорванные копии проводов по полной последовательности марок и объёмов."""

    def compact(text):
        return re.sub(r"\s+", "", text)

    for block in blocks:
        if block[0].name.startswith("Провод "):
            size = len(block)
            matches = []
            for i in range(len(result) - size + 1):
                span = result[i : i + size]
                if (
                    not span[0].name.startswith("Провод ")
                    or not span[0].mark
                    or not span[0].mark.endswith("-")
                ):
                    continue
                if any(
                    not b.sources
                    or b.qty_conflict
                    or b.unit != a.unit
                    or a.quantity != b.quantity
                    or b.section != a.section
                    or b.customer_supplied != a.customer_supplied
                    or any(_role(s) != "copy" for s in b.sources)
                    for a, b in zip(block, span)
                ):
                    continue
                if (
                    len(
                        {
                            (b.sources[0].file, b.sources[0].page, b.sources[0].table)
                            for b in span
                        }
                    )
                    != 1
                ):
                    continue
                if compact("".join(x.mark or "" for x in span)) == compact(
                    "".join(x.mark for x in block)
                ):
                    matches.append(i)
            if len(matches) == 1:
                start = matches[0]
                for a, b in zip(block, result[start : start + size]):
                    a.sources.extend(b.sources)
                    a.quantity_by_source.update(b.quantity_by_source)
                result[start : start + size] = block
                continue
        result.extend(block)
    return result
