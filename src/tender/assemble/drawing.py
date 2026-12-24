"""Дополнительная графическая спецификация. Другие документы не суммируем."""
import json
import re

from tender.schema import SourceRef


def is_grid(p):
    return len(p.sources) == 1 and (p.sources[0].snippet or "").startswith("PDFium · ")


def key(text):
    return re.sub(r"\s+", "", text.casefold())


def supports(p, item):
    if p.unit != item.unit or p.quantity != item.quantity or p.quantity is None:
        return False
    s = item.sources[0]
    name, mark = key(item.name), key(item.mark or "")
    for ref in p.sources:
        if ref.file == s.file:
            continue
        raw = key(ref.snippet or "")
        if mark and len(mark) >= 5 and name in raw and re.search(re.escape(mark) + r"(?![\d.,]\d|\d)",raw):
            return True
        if not mark and "комплектно" in (item.section or "").lower():
            tokens = set(re.findall(r"\w+",item.name.lower()))
            words = set(re.findall(r"\w+",(ref.snippet or "").lower()))
            if len(tokens) >= 3 and tokens <= words and "комплектно" in words:
                return True
    return False


def attach(result, items, warnings, register):
    # Внешние замечания проверяющего могут только заблокировать количество.
    # Эталоны здесь не читаются.
    checks = json.loads(register.read_text(encoding="utf8")) if register.exists() else []
    original = list(result)
    for item in items:
        s = item.sources[0]
        for check in checks:
            if item.quantity is None or check["source"] != s.model_dump(exclude_none=True):
                continue
            other = SourceRef.model_validate(check["reference"])
            msg = (f"{s.file}, с. {s.page}, {s.snippet.split(' |')[0]}, ряд {s.row} — {item.quantity:g} {item.unit}. "
                   f"{other.file}, {other.sheet} {other.row} — {check['value']}. "
                   "Расхождение. Согласовать количество.")
            item.quantity_by_source = {s.file:f"{item.quantity} {item.unit}",
                                       other.file:check["value"]}
            item.sources.append(other)
            item.qty_conflict = True
            item.quantity = None
            item.note = " ".join(filter(None, [item.note,msg]))
            warnings.append(msg)
            break
        matches = [p for p in original if supports(p,item)]
        if len(matches) == 1 and sum(supports(matches[0],x) for x in items) == 1:
            p = matches[0]
            p.sources.append(s)
            p.quantity_by_source[s.file] = f"{item.quantity:g} {item.unit}"
        else:
            if matches:
                warnings.append(f"{s.file}, с. {s.page}, ряд {s.row} — возможный повтор")
            result.append(item)
