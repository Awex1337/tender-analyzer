"""Различия результатов по фиксированным строкам эталона. Сверка уже выполнена."""

import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from tender.evaluate import _OTHER_QTY_RE

from .files import require

OK, REVIEW, WORSE = 0, 2, 3
OUTCOMES = {OK: "ухудшений не обнаружено", REVIEW: "требуется проверка человеком",
            WORSE: "обнаружено ухудшение", 1: "достоверное сравнение невозможно"}

_FEATURES = ("name", "mark", "characteristics", "gost", "group", "section", "branch", "customer_supplied")


def _values(position, keys):
    return json.dumps([position[k] for k in keys], sort_keys=True, ensure_ascii=False)


def _sources(position):
    return sorted(json.dumps(s, sort_keys=True, ensure_ascii=False) for s in position["sources"])


def _identity(position):
    return _values(position, (*_FEATURES, "site", "site_written")), tuple(_sources(position))


def _repeated_results(part):
    positions = [row["match"]["position"] for row in part["rows"] if row["match"]]
    positions.extend(row["position"] for row in part["extras"])
    return {key for key, n in Counter(map(_identity, positions)).items() if n > 1}


def _amount(position):
    return (position["quantity"], _OTHER_QTY_RE.findall(position["note"] or ""),
            position["quantity_by_source"])


@dataclass
class Change:
    before: dict | None
    after: dict | None
    labels: list[str] = field(default_factory=list)
    review: bool = False


@dataclass
class Diff:
    rows: list[Change] = field(default_factory=list)
    extras: list[Change] = field(default_factory=list)
    numbers: Counter = field(default_factory=Counter)
    reasons: list[str] = field(default_factory=list)

    @property
    def outcome(self):
        if self.reasons:
            return WORSE
        if any(row.review for group in (self.rows, self.extras) for row in group):
            return REVIEW
        return OK


def _paired(left, right, stats):
    change = Change(left, right, ["найдена в обоих"])
    a, b = left["position"], right["position"]
    if left["quantity"] != right["quantity"]:
        if None in (left["quantity"], right["quantity"]):
            change.labels.append("изменились данные о количестве")
            stats["unknown_change"] += 1
            change.review = True
        elif right["quantity"]:
            change.labels.append("количество исправлено")
            stats["fixed"] += 1
        else:
            change.labels.append("количество испорчено")
            stats["spoiled"] += 1
            change.review = True
    elif _amount(a) != _amount(b):
        change.labels.append("количество изменилось при той же оценке")
        stats["changed_amount"] += 1

    fields_changed = False
    for label, changed in (
        ("единица", (a["unit"], a["unit_raw"]) != (b["unit"], b["unit_raw"])),
        ("категория", a["category"] != b["category"]),
        ("объект", (a["site"], a["site_written"]) != (b["site"], b["site_written"])),
        ("источник", _sources(a) != _sources(b)),
        ("позиция", _values(a, _FEATURES) != _values(b, _FEATURES)),
        ("способ сверки", left["method"] != right["method"]),
    ):
        if changed:
            fields_changed = True
            change.labels.append("смена — " + label)
            change.review = True
    if fields_changed:
        stats["fields"] += 1
    if _identity(a) != _identity(b):
        stats["replacement"] += 1
    return change


def _extra_groups(items):
    groups = defaultdict(lambda: defaultdict(list))
    for item in items:
        position = item["position"]
        # Мультимножество. Сначала снимаем точные повторы, независимо от порядка.
        variant = _values(position, ("quantity", "unit", "unit_raw", "category", "note", "quantity_by_source"))
        groups[_identity(position)][variant].append(item)
    return groups


def _extras(before, after, diff):
    old, new = _extra_groups(before), _extra_groups(after)
    for key in sorted(old.keys() | new.keys()):
        a, b = old[key], new[key]
        for variant in sorted(a.keys() & b.keys()):
            while a[variant] and b[variant]:
                diff.extras.append(Change(a[variant].pop(), b[variant].pop(), ["без изменений"]))
        left = [row for group in a.values() for row in group]
        right = [row for group in b.values() for row in group]
        if left and right:
            p = left[0]["position"]
            if len(left) == len(right) == 1 and any(
                p[k] for k in ("site", "site_written", "mark", "characteristics", "gost", "sources", "branch")
            ):
                diff.extras.append(Change(left[0], right[0], ["лишняя изменилась"], True))
                diff.numbers["extra_changed"] += 1
            else:
                # Без надёжного соответствия не назначаем пары даже по порядку.
                for row in left:
                    diff.extras.append(Change(row, None, ["неоднозначно до"], True))
                for row in right:
                    diff.extras.append(Change(None, row, ["неоднозначно после"], True))
                diff.numbers["uncertain"] += len(left) + len(right)
        else:
            diff.numbers["gone"] += len(left)
            diff.numbers["added"] += len(right)
            for row in left:
                diff.extras.append(Change(row, None, ["исчезла"]))
            for row in right:
                diff.extras.append(Change(None, row, ["новая"], True))


def compare_list(before: dict, after: dict, kind: str) -> Diff:
    diff = Diff()
    a, b = before["counts"], after["counts"]
    require(a["gold"] == b["gold"] > 0, "Разные или пустые эталоны.")
    # Знаменатели равны. Решение не зависит от округления долей.
    if b["matched"] < a["matched"]:
        diff.reasons.append("снизилась полнота")
    if b["quantity_ok"] < a["quantity_ok"]:
        diff.reasons.append("меньше верных количеств")
    if kind == "assembled" and b["extra"] > a["extra"]:
        diff.reasons.append("больше лишних строк")

    reference_fields = (*_FEATURES, "site", "site_written", "quantity", "unit")
    repeats = Counter(_values(row["gold"], reference_fields) for row in before["rows"])
    repeated = _repeated_results(before) | _repeated_results(after)
    for old, new in zip(before["rows"], after["rows"], strict=True):
        require(old["id"] == new["id"] and old["gold"] == new["gold"], "Изменились строки эталона.")
        left, right = old["match"], new["match"]
        if left and right:
            change = _paired(left, right, diff.numbers)
        elif left:
            change = Change(left, None, ["потеряна"], True)
            diff.numbers["lost"] += 1
        elif right:
            change = Change(None, right, ["найдена впервые"])
            diff.numbers["found"] += 1
        else:
            change = Change(None, None, ["пропущена в обоих"])
        if (left and left["quantity"] is True) and (not right or right["quantity"] is not True):
            diff.numbers["lost_correct"] += 1
            change.review = True
        changed = bool(left) != bool(right) or len(change.labels) > 1
        if changed and (repeats[_values(old["gold"], reference_fields)] > 1 or any(
            _identity(m["position"]) in repeated for m in (left, right) if m
        )):
            change.labels.append("повтор, проверить соответствие")
            change.review = True
            diff.numbers["uncertain"] += 1
        diff.rows.append(change)
    _extras(before["extras"], after["extras"], diff)
    return diff
