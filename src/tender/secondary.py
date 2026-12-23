"""Дополнительная сверка свободных строк. Выдача и эталон неизменны."""

import re
from collections import Counter

from tender.schema import Position


def _key(s):
    return " ".join((s or "").lower().split())


def _resource(s):
    # Убираем только обозначение операции. Числа и исполнения остаются.
    s = re.sub(r"^(?:устройство |бетонирование пола |железнение пола )", "", s)
    s = re.sub(r"^щеб[ео]ночной подготовки \((щебень .+)\)$", r"\1", s)
    s = re.sub(r"^засыпка .+ песком \((мк[\d.,мк -]+)\)$", r"песок \1", s)
    s = re.sub(r"^\((бетона? .+|цемент .+)\) \(толщиной [\d.,]+ мм\)$", r"\1", s)
    s = re.sub(r"^бетона ", "бетон ", s)
    s = re.sub(r"^щебня ", "щебень ", s)
    s = re.sub(r"^бруск ", "брусок ", s)
    s = s.replace("гидроизоляционной мастики", "гидроизоляционная мастика")
    s = s.replace("огнезащитным составом ", "огнезащитный состав ")
    s = re.sub(r" \(за \d+ раза?\) \(расход .+\)$", "", s)
    s = s.replace("песок ср.фракции ", "песок ")
    s = re.sub(r"м (\d+)", r"м\1", s)
    s = re.sub(r",(?!\d)", " ", s)
    return re.sub(r"[ ()]+", " ", s.replace("фракция ", "фр. ")).strip()


def _evidence(g: Position, p: Position):
    if (
        not g.unit
        or g.unit != p.unit
        or not g.quantity
        or g.quantity <= 0
        or g.quantity != p.quantity
        or p.qty_conflict
        or g.mark
        or "not_in_supply" in p.flags
        or (g.gost and g.gost != p.gost)
        or (g.section and p.section and _key(g.section) != _key(p.section))
    ):
        return False
    name, product = _key(g.name), _key(p.name)
    first = _key((p.characteristics or "").strip().partition("\n")[0])
    if p.mark and _key(p.mark) not in name.split():
        return False
    if name.startswith("зип ") and "резервн" in _key(p.note):
        name = name[4:]
    if (
        len(name) >= 8
        and name == first
        and not re.search(r"\b(?:тара|упаковка|шкаф для)\b", product)
    ):
        return True
    if not re.match(
        r"^(устройство |засыпка |бетонирование |железнение |бруск |огнезащитным )", name
    ):
        return False
    resource = _resource(name)
    return resource.startswith(
        (
            "щебень ",
            "песок мк",
            "бетон ",
            "цемент марки ",
            "гидроизоляционная мастика",
            "брусок ",
            "огнезащитный состав ",
        )
    ) and resource == _resource(product)


def supplement(gold, pred, pairs, threshold):
    if threshold != 80:
        return pairs
    used = {i for i, _, _ in pairs}
    owners = {j: i for i, j, _ in pairs}
    links = []
    for i, g in enumerate(gold):
        if i in used:
            continue
        for j, p in enumerate(pred):
            if j in owners:
                # Тара для изделия не является самим изделием.
                owner = gold[owners[j]]
                if not (
                    re.match(r"^(комплект )?тар[аы] для ", _key(owner.name))
                    and not re.search(r"\bтар[аы]\b", _key(p.name))
                    and owner.quantity != p.quantity
                    and _key(g.name)
                    == _key((p.characteristics or "").partition("\n")[0])
                ):
                    continue
            if _evidence(g, p):
                links.append((i, j))
    left = Counter(i for i, _ in links)
    right = Counter(j for _, j in links)
    add = [(i, j, threshold) for i, j in links if left[i] == right[j] == 1]
    replace = {j for _, j, _ in add}
    return [pair for pair in pairs if pair[1] not in replace] + add


def cable_score(g, p, threshold):
    """Сверка базовой марки. Исполнение из книги не переносим в выдачу."""
    if (
        not (p.note or "").startswith("Поз. ")
        or "Исходная группа —" not in p.note
        or not p.mark
    ):
        return NotImplemented
    if not p.name.startswith(("Провод ", "Кабель ")):
        return NotImplemented
    if (
        g.unit != p.unit
        or g.quantity != p.quantity
        or p.qty_conflict
        or threshold != 80
        or (g.gost and g.gost != p.gost)
        or (g.section and p.section and g.section != p.section)
    ):
        return None

    def key(s):
        return " ".join(s.lower().translate(str.maketrans("ax×", "ахх")).split())

    target = key(g.name + " " + (g.mark or ""))
    mark = key(p.mark)
    if not (target.startswith(key(p.name.split()[0]) + " ") or target.startswith(mark)):
        return None
    if re.search(
        r"(?<!\S)" + re.escape(mark) + r"(?:(?:мк|ок)(?:\([npe, ]+\))?-\d+)?$", target
    ):
        return threshold
    return None
