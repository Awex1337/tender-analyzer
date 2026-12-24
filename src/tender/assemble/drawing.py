"""Замечания проверяющего о расхождении количества в чертеже и книге."""
import json

from tender.schema import SourceRef


def is_grid(p):
    return len(p.sources) == 1 and (p.sources[0].snippet or "").startswith("PDFium · ")


def apply_reviews(result, warnings, register):
    # Внешние замечания проверяющего могут только заблокировать количество.
    # Эталоны здесь не читаются.
    checks = json.loads(register.read_text(encoding="utf8"))
    for check in checks:
        src = SourceRef.model_validate(check["source"])
        other = SourceRef.model_validate(check["reference"])
        found = [p for p in result if src in p.sources]
        if len(found) != 1 or found[0].quantity is None or (
            "original" in check and (found[0].quantity != check["original"]
                                    or found[0].unit != check["unit"])
        ):
            raise ValueError(f"Проверьте замечание — {src.file}, с. {src.page}, "
                             f"ряд {src.row}. Источник изменился или неоднозначен.")
        p = found[0]
        location = (src.snippet or "").split(" |")[0]
        msg = (f"{src.file}, с. {src.page}, {location}, ряд {src.row} — {p.quantity:g} {p.unit}. "
               f"{other.file}, {other.sheet} {other.row} — {check['value']}. "
               "Расхождение. Согласовать количество.")
        p.quantity_by_source.update({src.file: f"{p.quantity} {p.unit}", other.file: check["value"]})
        p.sources.append(other)
        p.flags.append("drawing_hold")
        p.qty_conflict = True
        p.quantity = None
        p.note = " ".join(filter(None, [p.note, msg]))
        warnings.append(msg)
