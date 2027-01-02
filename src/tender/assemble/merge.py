"""Сборка перечня в предметы: ранги источников и привязка чертежей к строкам ВОР."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

from tender.assemble.compare import (
    compare_text,
    numbers,
    quantities_agree,
    quantity_variants,
    same_item,
    similarity,
    sum_key,
)
from tender.normalize import norm_text
from tender.schema import QTY_MIXED, QTY_UNALLOCATED, QTY_UNVERIFIED, Branch, Position, SourceRef
from tender.sites import differ

__all__ = [
    "Item",
    "source_rank",
    "link_by_code",
    "sum_within",
    "merge_documents",
    "build_positions",
]

# Ранги источников: чертёж, таблица PDF, строка ВОР, опросный лист, текст.
_RANK_BY_KIND: dict[str, int] = {"docx": 1, "pdf": 2, "vor": 3, "quest": 4, "text": 5}

# Надбавка за скан с распознаванием.
_OCR_PENALTY = 10

# Слова имени минимум такой длины участвуют в префиксах.
_MIN_WORD_LEN = 4

# Длина префикса слова.
_PREFIX_LEN = 3

# Столько одинаковых строк нужно, чтобы считать, что один документ повторяет другой.
_SUMMARY_MATCHES = 3

# Доля строк документа, которую должен повторить сводный.
_SUMMARY_SHARE = 0.5

# Точность округления суммарного количества.
_QTY_PRECISION = 6

# Надбавка за каждый дополнительный файл к доверенности предмета.
_CONFIDENCE_PER_FILE = 0.05

# Максимальная доверенность итоговой позиции.
_CONFIDENCE_MAX = 0.99


@dataclass
class Item:
    """Предмет перечня: позиции-источники и строки, к которым они привязаны."""

    members: list[Position]
    rows: list[list[Position]]


def _kind(p: Position) -> str:
    """Вид источника позиции по её первой ссылке."""
    if not p.sources:
        return "text"
    src = p.sources[0]
    if src.sheet is not None:
        return "vor"
    if src.file.lower().endswith(".docx"):
        return "docx" if src.table is not None else "text"
    if src.table is not None:
        return "pdf"
    return "quest"


def source_rank(p: Position) -> int:
    """Ранг источника позиции: меньше — надёжнее; скан с OCR получает +10."""
    rank = _RANK_BY_KIND[_kind(p)]
    if p.sources and p.sources[0].ocr is True:
        rank += _OCR_PENALTY
    return rank


def _digits(p: Position) -> set[str]:
    """Целые числа из имени позиции без разделителей."""
    sizes, rest = numbers(norm_text(p.name))
    return {re.sub(r"\D", "", x) for x in sizes | set(rest)}


def _prefixes(p: Position) -> set[str]:
    """Трёхсимвольные префиксы длинных слов имени позиции."""
    return {
        word[:_PREFIX_LEN]
        for word in re.findall(rf"[а-яa-z]{{{_MIN_WORD_LEN},}}", norm_text(p.name))
    }


def _vor_rows(positions: list[Position]) -> list[tuple[int, Position]]:
    """Индексы строк ВОР в порядке следования в перечне."""
    return [(index, p) for index, p in enumerate(positions) if _kind(p) == "vor"]


def _code(p: Position) -> str | None:
    """Нормализованный шифр чертежа или ``None``, если его нет."""
    if not p.sources:
        return None
    sheet_code = p.sources[0].sheet_code
    if not sheet_code:
        return None
    return norm_text(sheet_code)


def _matches(p: Position, row: Position, code: str) -> bool:
    """Подходит ли строка ВОР чертежу ``p`` по шифру, количеству, словам и числам."""
    if code not in norm_text(f"{row.section or ''} {row.note or ''}"):
        return False
    if not quantities_agree(p, row):
        return False
    if not _prefixes(p) & _prefixes(row):
        return False
    return _digits(p) <= _digits(row)


def _matches_quest(p: Position, row: Position, code: str) -> bool:
    """Подходит ли строка ВОР опросному листу ``p``: шифр есть в примечании."""
    return code in norm_text(row.note or "")


def link_by_code(positions: list[Position]) -> dict[int, int]:
    """Привязка индексов чертежей и опросных листов к индексам строк ВОР.

    Для каждой позиции-чертежа или опросного листа с шифром берётся первая
    подходящая строка ВОР, которой ещё не назначена привязка.
    """
    rows = _vor_rows(positions)
    links: dict[int, int] = {}
    used: set[int] = set()

    for index, p in enumerate(positions):
        kind = _kind(p)
        if kind == "vor":
            continue
        code = _code(p)
        if code is None:
            continue
        for row_index, row in rows:
            if row_index in used or differ(p.site, row.site):
                continue
            suitable = _matches_quest(p, row, code) if kind == "quest" else _matches(p, row, code)
            if suitable:
                links[index] = row_index
                used.add(row_index)
                break
    return links


def _area(p: Position) -> tuple:
    """Область суммирования позиции.

    Позиции без ссылок не суммируются, строки ВОР различаются по листу, таблицы
    DOCX — по номеру таблицы, а весь PDF-документ образует одну область.
    """
    if not p.sources:
        return ("none", id(p))
    src = p.sources[0]
    kind = _kind(p)
    if kind == "vor":
        return (src.file, src.sheet)
    if kind in ("docx", "text"):
        return (src.file, src.table)
    return (src.file,)


def _has_unverified(rows: list[Position]) -> bool:
    """Есть ли слагаемое, для которого модель предложила неподтверждённое число."""
    return any(row.quantity is None and QTY_UNVERIFIED in row.flags for row in rows)


def _total(members: list[Position]) -> float | None:
    """Сумма известных количеств, округлённая до шести знаков, или ``None``."""
    # Частичная сумма не должна попасть даже в промежуточный итог по документу.
    if _has_unverified(members):
        return None
    known = [p.quantity for p in members if p.quantity is not None]
    if not known:
        return None
    return round(sum(known), _QTY_PRECISION)


def _sheet(p: Position) -> str | None:
    """Лист ВОР позиции или ``None``."""
    if not p.sources:
        return None
    return p.sources[0].sheet


def _vor_groups(items: list[Item]) -> dict[tuple, list[Item]]:
    """Группы предметов по (файл, сравнимый текст, единица) для строк ВОР."""
    groups: dict[tuple, list[Item]] = {}
    for item in items:
        first = item.members[0]
        if _kind(first) != "vor":
            continue
        src = first.sources[0]
        groups.setdefault((src.file, sum_key(first), first.unit), []).append(item)
    return groups


def _other_sheet_note(item: Item, others: list[Item]) -> tuple[str, list[str]]:
    """Текст «также на листе …» и флаги для предмета с несколькими листами.

    В примечание попадают только те предметы группы, которые лежат на другом
    листе и имеют известное суммарное количество. Сумма берётся из первой
    позиции предмета: у предмета с привязанным чертежом в ``members`` есть ещё и
    чертёж, и его количество суммировать нельзя.
    """
    first = item.members[0]
    own_sheet = _sheet(first)
    parts: list[str] = []
    for other in others:
        if other is item or differ(first.site, other.members[0].site):
            continue
        if _sheet(other.members[0]) == own_sheet:
            continue
        total = other.members[0].quantity
        if total is None:
            continue
        unit = other.members[0].unit or ""
        parts.append(f"также на листе «{_sheet(other.members[0])}»: {total:g} {unit}".strip())
    if not parts:
        return "", list(first.flags)
    note = "; ".join([*([first.note] if first.note else []), *parts])
    flags = [*first.flags]
    if "other_sheets" not in flags:
        flags.append("other_sheets")
    return note, flags


def sum_within(positions: list[Position], links: dict[int, int]) -> list[Item]:
    """Собрать предметы перечня суммированием позиций внутри области.

    Строки ВОР, к которым привязан чертёж или опросный лист, всегда образуют
    отдельный предмет и к другим строкам не добавляются. Остальные позиции
    группируются по области, сравнимому тексту и единице; к предмету строки ВОР
    добавляется привязанная к ней позиция, а один материал на нескольких листах
    одной книги получает пометку ``other_sheets``.

    Args:
        positions: Позиции перечня в порядке следования.
        links: Результат :func:`link_by_code`: индекс привязанной позиции —
            индекс строки ВОР.

    Returns:
        Список предметов в порядке первого появления группы.
    """
    linked_rows = set(links.values())
    groups: dict[tuple, list[Position]] = {}
    order: list[tuple] = []

    for index, p in enumerate(positions):
        if index in links:
            continue
        if _kind(p) == "vor" and index in linked_rows:
            key = ("vor", index)
        else:
            key = (_area(p), sum_key(p), p.unit, p.site)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(p)

    items: list[Item] = []
    for key in order:
        members = groups[key]
        first = members[0].model_copy(update={"quantity": _total(members)})
        item_members: list[Position] = [first]
        rows: list[list[Position]] = [list(members)]
        if key[0] == "vor":
            for index, row_index in links.items():
                if row_index != key[1]:
                    continue
                linked = positions[index]
                item_members.append(linked.model_copy())
                rows.append([linked])
        items.append(Item(members=item_members, rows=rows))

    for group in _vor_groups(items).values():
        for item in group:
            first = item.members[0]
            sheets = {_sheet(other.members[0]) for other in group if not differ(first.site, other.members[0].site)}
            if len(sheets) < 2:
                continue
            note, flags = _other_sheet_note(item, group)
            if "other_sheets" not in flags:
                flags = [*flags, "other_sheets"]
            update: dict[str, object] = {"flags": flags}
            if note:
                update["note"] = note
            item.members[0] = item.members[0].model_copy(update=update)

    return items


def _vor_files(item: Item) -> set[str]:
    """Файлы книги ВОР среди членов предмета."""
    return {
        p.sources[0].file
        for p in item.members
        if _kind(p) == "vor" and p.sources and p.sources[0].file
    }


def _shares_area(item: Item, group: Item) -> bool:
    """Пересекаются ли области суммирования предмета и группы."""
    areas = {_area(p) for p in group.members}
    return any(_area(p) in areas for p in item.members)


def _pdf_file(item: Item) -> str | None:
    """PDF, из которого взят предмет; для других источников ``None``."""
    first = item.members[0]
    return first.sources[0].file if _kind(first) == "pdf" else None


def summary_files(items: list[Item]) -> set[str]:
    """PDF, которые повторяют ведомости других документов: сводные записки и тома.

    Сводный документ повторяет (название и количество) большую часть двух других, а те
    между собой почти не сходятся: каждый описывает свою систему.
    """
    keys: dict[str, set[tuple]] = {}
    for item in items:
        file = _pdf_file(item)
        if file is not None:
            for row in item.rows[0]:
                if row.quantity is not None:
                    keys.setdefault(file, set()).add((sum_key(row), row.unit, row.quantity))
    result: set[str] = set()
    for file, own in keys.items():
        partners = [
            other
            for other in keys
            if other != file
            and len(own & keys[other]) >= max(_SUMMARY_MATCHES, len(keys[other]) * _SUMMARY_SHARE)
        ]
        if any(
            len(keys[a] & keys[b]) < _SUMMARY_MATCHES
            for index, a in enumerate(partners)
            for b in partners[index + 1 :]
        ):
            result.add(file)
    return result


def _separate_needs(item: Item, group: Item, summaries: set[str]) -> bool:
    """True, когда разделы двух систем называют разное количество одного материала.

    Это две потребности, а не противоречие: противоречить разделу может только
    документ, который его повторяет, то есть сводный.
    """
    file = _pdf_file(item)
    if file is None or file in summaries:
        return False
    others = [
        member
        for member in group.members
        if _kind(member) == "pdf" and member.sources[0].file not in summaries | {file}
    ]
    return bool(others) and not any(quantities_agree(item.members[0], other) for other in others)


def _can_merge(item: Item, group: Item, summaries: set[str]) -> bool:
    """Можно ли добавить предмет в группу: один объект, разные области, книги ВОР и одна потребность."""
    if any(differ(own.site, other.site) for own in item.members for other in group.members):
        return False
    if _shares_area(item, group) or _separate_needs(item, group, summaries):
        return False
    return not (_vor_files(item) & _vor_files(group))


def _shares_file(item: Item, group: Item) -> bool:
    """Есть ли у предмета и группы член с одинаковым видом источника и файлом."""
    keys = {
        (_kind(p), p.sources[0].file)
        for p in item.members
        if p.sources and p.sources[0].file
    }
    return any(
        (_kind(p), p.sources[0].file) in keys
        for p in group.members
        if p.sources and p.sources[0].file
    )


def _best_group(item: Item, groups: list[Item], summaries: set[str]) -> Item | None:
    """Лучшая группа для предмета по паре «совпадение количества, сходство текста»."""
    best: Item | None = None
    best_score: tuple[bool, float] | None = None
    for group in groups:
        if not _can_merge(item, group, summaries):
            continue
        same_file = _shares_file(item, group)
        score: tuple[bool, float] | None = None
        for a in group.members:
            for b in item.members:
                if same_item(a, b) is None:
                    continue
                agree = quantities_agree(a, b)
                if same_file and not agree:
                    continue
                candidate = (agree, sum(similarity(compare_text(a), compare_text(b))))
                if score is None or candidate > score:
                    score = candidate
        if score is not None and (best_score is None or score > best_score):
            best = group
            best_score = score
    return best


def _ranked(item: Item) -> Item:
    """Предмет с членами и строками в порядке возрастания ранга источника.

    Пары ``members[k]`` / ``rows[k]`` не расходятся: если число строк не совпадает
    с числом членов, порядок остаётся исходным. Входной предмет не изменяется.
    """
    if len(item.rows) != len(item.members):
        return item
    order = sorted(range(len(item.members)), key=lambda k: source_rank(item.members[k]))
    return Item(
        members=[item.members[k] for k in order],
        rows=[item.rows[k] for k in order],
    )


def _quantities(rows: list[Position]) -> Counter[float]:
    """Известные количества строк с числом повторов."""
    return Counter(row.quantity for row in rows if row.quantity is not None)


def _most_detailed_first(item: Item) -> Item:
    """Поставить главным PDF, где тот же предмет расписан на большее число строк.

    Одна вещь бывает нужна в двух системах: в разделе каждой системы она стоит одной
    строкой, а в сводной ведомости — двумя. По одной строке вторая потребность теряется.
    Другой документ становится главным, только если он того же ранга, у всех его строк
    есть количество и среди них есть все количества прежнего главного документа.
    """
    if len(item.rows) != len(item.members) or not item.members or _kind(item.members[0]) != "pdf":
        return item
    main = _quantities(item.rows[0])
    if not main or sum(main.values()) != len(item.rows[0]):
        return item
    best = 0
    for index in range(1, len(item.members)):
        rows = item.rows[index]
        if source_rank(item.members[index]) != source_rank(item.members[0]) or _kind(item.members[index]) != "pdf":
            continue
        found = _quantities(rows)
        if len(rows) > len(item.rows[best]) and sum(found.values()) == len(rows) and not main - found:
            best = index
    if not best:
        return item
    order = [best, *(index for index in range(len(item.members)) if index != best)]
    return Item(
        members=[item.members[index] for index in order], rows=[item.rows[index] for index in order]
    )


def _main_rows(item: Item) -> list[Position]:
    """Строки главной группы предмета: первая строка ``rows`` или сам ``main``."""
    if item.rows and item.rows[0]:
        return list(item.rows[0])
    return [item.members[0]] if item.members else []


def _other_rows(item: Item) -> list[Position]:
    """Все строки предмета кроме строк главной группы."""
    head = {id(position) for position in _main_rows(item)}
    rows: list[Position] = []
    for row in item.rows:
        for position in row:
            if id(position) not in head:
                rows.append(position)
    return rows


def _compatible_units(left: str | None, right: str | None) -> bool:
    """Для подстановки допустимы только одинаковые единицы или известная смена масштаба."""
    return left == right or {left, right} in ({"м", "км"}, {"кг", "т"})


def _fallback_pair(
    unit: str | None, candidates: list[Position]
) -> tuple[float | None, str | None]:
    """Первый полный итог в порядке документов вместе с его единицей."""
    for candidate in candidates:
        if candidate.quantity is None or not candidate.unit:
            continue
        if not unit or unit == candidate.unit:
            return candidate.quantity, candidate.unit
        if _compatible_units(unit, candidate.unit):
            # Только базовая пара. Варианты по массе изделия здесь не подходят.
            return quantity_variants(candidate)[0]
    return None, unit


def _common_unit(main: Position, members: list[Position]) -> str | None:
    """Единица предмета: единица ``main`` или единица agreeing-члена."""
    if main.unit:
        return main.unit
    for member in members:
        if member is main or not member.unit:
            continue
        if quantities_agree(main, member):
            return member.unit
    return None


def _first_field(
    members: list[Position], field: str
) -> str | None:
    """Первое непустое значение поля ``field`` среди членов предмета."""
    for member in members:
        value = getattr(member, field)
        if value:
            return value
    return None


def _common_confidence(members: list[Position]) -> float | None:
    """Максимальная доверенность с надбавкой за разные файлы, не выше 0.99."""
    known = [m.confidence for m in members if m.confidence is not None]
    if not known:
        return None
    files = {
        src.file
        for member in members
        for src in member.sources
        if src.file
    }
    bonus = _CONFIDENCE_PER_FILE * (max(len(files), 1) - 1)
    return min(max(known) + bonus, _CONFIDENCE_MAX)


def _quantity_by_source(members: list[Position]) -> dict[str, str]:
    """«файл: количество с единицей» по первому члену каждого файла."""
    result: dict[str, str] = {}
    for member in members:
        if member.quantity is None or not member.sources:
            continue
        file = member.sources[0].file
        if not file or file in result:
            continue
        unit = member.unit or ""
        result[file] = f"{member.quantity:g} {unit}".strip()
    return result


def _base_unit(p: Position) -> str | None:
    """Базовая единица количества позиции: первое значение из ``quantity_variants``."""
    variants = quantity_variants(p)
    return variants[0][1] if variants else None


def _conflict_flags(
    main: Position, members: list[Position], skip: set[int] | None = None
) -> tuple[bool, list[str]]:
    """Признак конфликта количества и флаг ``units_differ`` по остальным членам.

    Конфликт ставится, когда количество члена расходится с количеством ``main`` и
    базовые единицы совпадают или одна из них неизвестна; при заведомо разных
    единицах вместо конфликта добавляется флаг ``units_differ``.

    Члены из ``skip`` (идентификаторы строк главной группы) не участвуют в
    сравнении: родственные строки одной группы не противоречат друг другу.
    """
    if main.quantity is None:
        return False, []
    conflict = False
    units_differ = False
    base_main = _base_unit(main)
    for member in members:
        if member is main or member.quantity is None:
            continue
        if skip is not None and id(member) in skip:
            continue
        if quantities_agree(main, member):
            continue
        base_other = _base_unit(member)
        if base_main is not None and base_other is not None and base_main != base_other:
            units_differ = True
        else:
            conflict = True
    return conflict, ["units_differ"] if units_differ else []


def _collect_sources(positions: list[Position]) -> list[SourceRef]:
    """Источники строк в порядке следования, без повторов."""
    result: list[SourceRef] = []
    seen: set[tuple] = set()
    for position in positions:
        for src in position.sources:
            key = (
                src.file,
                src.sheet,
                src.page,
                src.row,
                src.table,
                src.snippet,
                src.sheet_code,
                src.sheet_title,
                src.ocr,
            )
            if key in seen:
                continue
            seen.add(key)
            result.append(src)
    return result


def _merge_note(base: str | None, extra: str | None) -> str | None:
    """Дописать ``extra`` к ``base`` через «; »."""
    parts = [part for part in (base, extra) if part]
    return "; ".join(parts) if parts else None


def _summed_note(rows: list[Position]) -> str | None:
    """Текст «сложено: 600 + 2905 + 35» по известным количествам строк."""
    known = [row.quantity for row in rows if row.quantity is not None]
    if len(known) < 2:
        return None
    return "сложено: " + " + ".join(f"{qty:g}" for qty in known)


def _is_mixed(position: Position) -> bool:
    """True, когда в ячейке позиции было несколько количеств и её число неизвестно."""
    return position.quantity is None and QTY_MIXED in position.flags


def _incomplete_note(rows: list[Position], *, multiple: bool) -> str | None:
    """Сохранить причины пропусков и известные слагаемые отдельно для каждого документа."""
    parts = []
    if _has_unverified(rows):
        parts.append("итог по ведомости не подтверждён")
    if any(row.quantity is None and QTY_UNVERIFIED not in row.flags and not _is_mixed(row)
           for row in rows):
        parts.append("в исходных строках есть пропуск количества")
    parts.extend(row.note for row in rows if _is_mixed(row) and row.note)
    known = [f"{row.quantity:g}" for row in rows if row.quantity is not None]
    if known:
        values = " + ".join(known)
        if multiple and rows[0].unit:
            values += f" {rows[0].unit}"
        parts.append(f"в других строках: {values}")
    if not parts:
        return None
    text = "; ".join(parts)
    if multiple and rows[0].sources:
        return f"{rows[0].sources[0].file}: {text}"
    return text


def _agreed_branch(row: Position, others: list[Position]) -> Branch | None:
    """Во что входит строка, если таблицы других документов с этим согласны.

    Когда в другой таблице та же вещь стоит отдельной позицией, состав под вопросом:
    строка остаётся отдельной.
    """
    if row.branch is None or row.branch.kind != "kit":
        return row.branch
    listed = [other for other in others if other.sources and other.sources[0].table is not None]
    return row.branch if all(o.branch is not None and o.branch.kind == "kit" for o in listed) else None


def build_positions(item: Item) -> list[Position]:
    """Собрать итоговые позиции перечня из одного предмета.

    Члены предмета упорядочиваются по :func:`source_rank` (устойчиво), главной
    считается member с наименьшим рангом, её строки — ``item.rows[0]``. Количества разных
    документов не складываются: для строк ВОР берётся уже суммарное количество
    главной позиции, для остальных строк возвращается по позиции на каждую строку
    с её собственным источником.

    Строка с несколькими количествами в ячейке (``qty_mixed``) не берёт число у
    соседних строк своего документа и сохраняет пометку: количество ей может дать
    только другой документ. Если хотя бы одно слагаемое неизвестно, для
    подстановки нужен полный итог другого документа с совместимой единицей.
    У нескольких самостоятельных строк спецификации этот итог остаётся справочным.

    Args:
        item: Предмет, например результат :func:`sum_within` или
            :func:`merge_documents`.

    Returns:
        Список итоговых позиций; входные объекты не изменяются.
    """
    item = _most_detailed_first(_ranked(item))
    members = item.members
    if not members:
        return []

    main = members[0]
    main_rows = _main_rows(item)
    other_rows = _other_rows(item)

    # Проверяем исходные строки после сопоставления. Промежуточная сумма
    # известных строк не подтверждает полноту документа.
    complete = []
    incomplete = []
    for member, rows in zip(members, item.rows):
        if rows and all(row.quantity is not None for row in rows):
            complete.append(member)
        else:
            incomplete.append(rows)
    donors = [member for member in complete if member is not main]
    unit = _common_unit(main, members)
    fallback_qty, fallback_unit = _fallback_pair(main.unit, donors)
    gost = _first_field(members, "gost")
    characteristics = _first_field(members, "characteristics")
    category = _first_field(members, "category")
    section = _first_field(members, "section")
    group = _first_field(members, "group")
    confidence = _common_confidence(members)
    by_source = _quantity_by_source(complete)
    main_incomplete = any(row.quantity is None for row in main_rows)
    main_total = _total(main_rows) if not main_incomplete else None
    main_for_compare = main.model_copy(update={"quantity": main_total})
    qty_conflict, conflict_flags = _conflict_flags(main_for_compare, donors)
    if incomplete and main.unit and "units_differ" not in conflict_flags:
        if any(not _compatible_units(main.unit, m.unit) for m in members[1:]):
            conflict_flags.append("units_differ")

    incomplete_note = None
    for rows in incomplete:
        # Главная спецификация выпускается построчно со своими причинами.
        if rows is item.rows[0] and _kind(main) != "vor":
            continue
        if _has_unverified(rows) and QTY_UNVERIFIED not in conflict_flags:
            conflict_flags.append(QTY_UNVERIFIED)
        if any(_is_mixed(row) for row in rows) and QTY_MIXED not in conflict_flags:
            conflict_flags.append(QTY_MIXED)
        note = _incomplete_note(rows, multiple=len(members) > 1)
        incomplete_note = _merge_note(incomplete_note, note)

    common: dict[str, object] = {
        "unit": unit,
        "gost": gost,
        "characteristics": characteristics,
        "category": category,
        "section": section,
        "site": _first_field(members, "site"),
        "group": group,
        "confidence": confidence,
        "quantity_by_source": by_source,
        "qty_conflict": qty_conflict,
    }

    if _kind(main) == "vor":
        flags = [*main.flags]
        note = main.note
        quantity = main_total
        if main_incomplete:
            quantity, common["unit"] = fallback_qty, fallback_unit
            if _is_mixed(main):
                note = None  # Уже включено в примечание неполной группы.
        elif len(main_rows) > 1:
            if "summed" not in flags:
                flags.append("summed")
            note = _merge_note(note, _summed_note(main_rows))
        sources = _collect_sources([*main_rows, *other_rows])
        if any(src.ocr for src in sources) and "ocr" not in flags:
            flags.append("ocr")
        for flag in conflict_flags:
            if flag not in flags:
                flags.append(flag)
        return [
            main.model_copy(
                update={
                    **common,
                    "branch": _agreed_branch(main_rows[0], other_rows) if len(main_rows) == 1 else None,
                    "quantity": quantity,
                    "note": _merge_note(note, incomplete_note) if incomplete else note,
                    "flags": flags,
                    "sources": sources,
                }
            )
        ]

    result: list[Position] = []
    for row in main_rows:
        # Не переносить неоднозначность количества или единицы на соседние строки.
        local_flags = (QTY_MIXED, "pdf_unit_conflict")
        flags = [flag for flag in main.flags if flag not in local_flags]
        flags.extend(flag for flag in local_flags if flag in row.flags)
        quantity, row_unit = row.quantity, unit
        if "pdf_unit_conflict" in row.flags:
            row_unit = None
        elif "pdf_unit_conflict" in main.flags:
            row_unit = row.unit
        if quantity is None and fallback_qty is not None:
            if len(main_rows) == 1:
                quantity, row_unit = fallback_qty, fallback_unit
            else:
                # Сопоставлены группы. Привязки итога к отдельной строке нет,
                # даже если у всех остальных строк количества известны.
                flags.append(QTY_UNALLOCATED)
        for flag in conflict_flags:
            if flag not in flags:
                flags.append(flag)
        sources = _collect_sources([row, *other_rows])
        if any(src.ocr for src in sources) and "ocr" not in flags:
            flags.append("ocr")
        result.append(
            row.model_copy(
                update={
                    **common,
                    "branch": _agreed_branch(row, other_rows),
                    "quantity": quantity,
                    "unit": row_unit,
                    "note": _merge_note(row.note, incomplete_note) if incomplete else row.note,
                    "flags": flags,
                    "sources": sources,
                }
            )
        )
    return result


def merge_documents(items: list[Item]) -> list[Item]:
    """Объединить предметы разных документов, описывающие один и тот же предмет.

    Предметы сортируются по рангу источника (надёжные раньше), затем каждый
    добавляется в лучшую уже собранную группу. Группа пропускается, если области
    суммирования предмета и группы пересекаются или если у них есть строки ВОР из
    одной книги. Предметы без подходящей группы остаются отдельными.

    Args:
        items: Предметы перечня, например результат :func:`sum_within`.

    Returns:
        Список объединённых предметов; исходные предметы и их списки не меняются.
    """
    ordered = sorted(items, key=lambda item: min(source_rank(m) for m in item.members))
    groups: list[Item] = []
    summaries = summary_files(items)
    for item in ordered:
        group = _best_group(item, groups, summaries)
        if group is None:
            groups.append(Item(members=list(item.members), rows=list(item.rows)))
            continue
        group.members.extend(item.members)
        group.rows.extend(list(row) for row in item.rows)
    return groups

