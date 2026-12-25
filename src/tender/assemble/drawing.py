"""Замечания проверяющего о расхождении количества в чертеже и книге.

Новые замечания больше не записываются, а записанные раньше применяются при каждой сборке.
"""
import json

from tender.extract.base import name_similarity
from tender.schema import SourceRef

#: Сходство названия с текстом замечания, при котором это та же строка чертежа, в процентах.
_SAME_NAME = 80


def _noted_rows(result, check, src, other):
    """Строки перечня, к которым относится замечание.

    Раньше чертёж читался по-другому, и номер строки мог измениться. Тогда строка узнаётся
    по листу, количеству, единице и названию: оно записано в начале ссылки на книгу.
    """
    # В старых замечаниях нет пометки «лист чертежа», поэтому она не сравнивается.
    same = [src.model_copy(update={"drawing": value}) for value in (False, True)]
    exact = [p for p in result if any(source in p.sources for source in same)]
    if exact or "original" not in check:
        return exact
    return [
        p for p in result
        if (p.quantity, p.unit) == (check["original"], check["unit"])
        and any((s.file, s.page) == (src.file, src.page) for s in p.sources)
        and name_similarity(p.name, other.snippet or "") >= _SAME_NAME
    ]


def apply_reviews(result, warnings, register):
    # Внешние замечания проверяющего могут только заблокировать количество.
    # Эталоны здесь не читаются.
    checks = json.loads(register.read_text(encoding="utf8"))
    for check in checks:
        src = SourceRef.model_validate(check["source"])
        other = SourceRef.model_validate(check["reference"])
        found = _noted_rows(result, check, src, other)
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
