"""Отсев строк, которые не являются позициями оборудования или материалов."""

from __future__ import annotations

import re

from tender.normalize import norm_text
from tender.pdf.row_split import QTY_LINES_SEP
from tender.schema import (
    ESTIMATE_SUPPLY,
    EXISTING_SCHEME,
    LOAD_TABLE,
    PRODUCT_PARTS,
    QTY_MIXED,
    REQUIREMENTS_ONLY,
    WORK_VOLUME,
    Position,
    PositionList,
    RejectedPosition,
    SourceRef,
)

__all__ = [
    "REASON_HEADING",
    "REASON_MACHINES",
    "REASON_WORK",
    "REASON_WORK_VOLUME",
    "clean_positions",
]

# Точные формулировки причин отклонения.
_REASON_LEGEND = "легенда чертежа"
_REASON_GROUP = "строка-группа"
REASON_WORK = "работа"
REASON_WORK_VOLUME = "ведомость объёмов работ"
REASON_MACHINES = "машины и механизмы"
_REASON_WASTE = "отходы"
_REASON_EXISTING = "существующее оборудование"
_REASON_RESERVED = "место под оборудование"

# Примечание, которое состоит только из этого слова: «Существующий», «Зарезервировано».
# «Установка в существующий шкаф» — это поставка, поэтому сравнивается весь текст.
_INSTALLED_NOTE_RE = re.compile(r"существующ(?:ий|ая|ее|ие)")
_RESERVED_NOTE_RE = re.compile(r"зарезервирован(?:о|а|ы)?|резерв")
_REASON_STUCK = "слипшиеся строки таблицы"
_REASON_NORM = "норматив или документ"
_REASON_NO_QTY = "в тексте без количества"
_REASON_TOTAL = "итоговая строка"
_REASON_NOTE = "примечание"
REASON_HEADING = "заголовок раздела"

# Таблица целиком не о поставке: причина по признаку, который поставил разбор документа.
_FOREIGN_REASONS = {
    WORK_VOLUME: REASON_WORK_VOLUME,
    LOAD_TABLE: "таблица нагрузок",
    EXISTING_SCHEME: _REASON_EXISTING,
    PRODUCT_PARTS: "состав изделия",
    REQUIREMENTS_ONLY: "таблица требований без количества",
    ESTIMATE_SUPPLY: "оборудование или материал из сметы: в перечень берётся из спецификаций",
}

# Строка-группа: только название раздела поставки, без чего-либо ещё.
_GROUP_RE = re.compile(
    r"(?:оборудование|материалы?|изделия)(?: и (?:оборудование|материалы|изделия))?"
)

# Итоговая строка: слово итога стоит в начале («Итого», «Всего бетона», «Общая масса»).
_TOTAL_RE = re.compile(r"^(?:итого|всего|общ(?:ая|ий|ее)\s+(?:масса|вес|длина|объ?ем|количество))(?![а-я])")

# Примечание к таблице вместо позиции.
_NOTE_RE = re.compile(r"^примечани[ея](?![а-я])")

# Заголовок раздела спецификации: «Стандартные изделия», «Сборные железобетонные конструкции».
_HEADING_WORDS = (
    r"(?:оборудование|материалы|изделия|конструкции|детали|узлы|элементы|комплекты|документация"
    r"|сборочные единицы|(?:кабельная )?продукция)"
)
_HEADING_RE = re.compile(
    rf"(?:[а-я-]+(?:ые|ие|ое|ая) ){{0,3}}{_HEADING_WORDS}(?: и (?:[а-я-]+(?:ые|ие|ое|ая) ){{0,2}}{_HEADING_WORDS})?"
    r"|(?:раздел|часть|глава|таблица)\s*№?\s*\d.*"
)

# Работы и услуги: глагольное отглагольное название в именительном падеже.
_WORK_RE = re.compile(
    r"^(?:монтаж|демонтаж|наладка|пусконаладка|пусконаладочные работы|укладка|засыпка"
    r"|разработка|заделка|присоединение|испытани[ея]|проверка|измерени[ея]|выполнение"
    r"|доставка|прокладка\s+(?:\S+\s+)?(?:кабел|провод|труб|лини|сет|трасс)\S*)"
    r"(?=\s|$)"
)

# Единица измерения вида "1000 шт.-часов": цена, а не计量ная единица.
_PRICE_UNIT_RE = re.compile(r"^\d+\s*[а-яё]")

# Разделы вида "Машины и механизмы", "Ведомость потребностей в машинах".
_MACHINES_SECTION_RE = re.compile(r"машин|механизм|транспортн")
_MACHINES_HEAD_RE = re.compile(r"потребност|ведомост|перечен")

# Отходы: "отход" как отдельное слово, мусор, позиции утративших ценность.
# «Отходящая линия» — это присоединение, а не отходы.
_WASTE_RE = re.compile(r"(?<![а-я])отход(?!ящ)")
_WASTE_NAME_START_RE = re.compile(r"^мусор")
_WASTE_LOST_RE = re.compile(r"утративш")

# Слипшиеся строки таблицы: три и более числа подряд в примечании.
_STUCK_NOTE_RE = re.compile(r"^\d+(?:[.,]\d+)?(?:\s+\d+(?:[.,]\d+)?){2,}(?=\s*(?:;|$))")

# Сколько количеств в одной ячейке делают строку слипшимся куском таблицы, а не позицией.
_STUCK_QTY_COUNT = 4

# Норматив или документ: ГОСТ/СП/СНиП/ТУ/СТО целиком с номером.
_NORM_RE = re.compile(
    r"^(?:гост|сп|снип|ту|сто)(?:\s*р)?\s*[\d.]+(?:\s*-\s*\d+(?:-\d+)?)?(?:\s*[\d.]+)?$"
)

# Позиция, не входящая в поставку: помечается флагом, но сохраняется.
_NOT_IN_SUPPLY_RE = re.compile(r"не входит")
_SUPPLY_RE = re.compile(r"поставк")

# Максимальная длина названия строки-легенды чертежа.
_LEGEND_NAME_LEN = 200


def _is_docx_text(source: SourceRef | None) -> bool:
    """True, если источник — текстовый фрагмент DOCX (без листа, страницы и таблицы)."""
    if source is None:
        return False
    return source.sheet is None and source.page is None and source.table is None


def _is_stuck_block(position: Position) -> bool:
    """True, если в строку слиплось столько количеств, что позицией она быть не может.

    Числа такой строки стоят в начале примечания: «1 / 2 / 1 / 4». При двух-трёх
    количествах строка остаётся в перечне с пометкой: её легко исправить вручную.
    """
    if QTY_MIXED not in position.flags or not position.note:
        return False
    return len(position.note.split(";")[0].split(QTY_LINES_SEP)) >= _STUCK_QTY_COUNT


def _reject_reason(position: Position, n: str, sec: str) -> str | None:
    """Вернуть причину отклонения по первому сработавшему правилу."""
    name = position.name
    quantity = position.quantity
    unit = position.unit

    # 0. Строка таблицы, которая целиком не о поставке.
    for flag, reason in _FOREIGN_REASONS.items():
        if flag in position.flags:
            return reason

    # Примечание целиком говорит, что это уже стоит или под это оставлено место.
    remark = norm_text(position.note or "").strip(" .")
    if _INSTALLED_NOTE_RE.fullmatch(remark):
        return _REASON_EXISTING
    if _RESERVED_NOTE_RE.fullmatch(remark):
        return _REASON_RESERVED

    # 1. Легенда чертежа: условные обозначения или очень длинное название без количества.
    # Название строки с несколькими количествами длинное потому, что в ней слиты позиции.
    is_long = quantity is None and len(name) > _LEGEND_NAME_LEN and QTY_MIXED not in position.flags
    if n.startswith("условные обозначения") or is_long:
        return _REASON_LEGEND

    # 2. Строка-группа: название раздела поставки целиком.
    if _GROUP_RE.fullmatch(n):
        return _REASON_GROUP

    # 2а. Итоги, примечания и заголовки разделов спецификации.
    if _TOTAL_RE.match(n):
        return _REASON_TOTAL
    if quantity is None and _NOTE_RE.match(n):
        return _REASON_NOTE
    # Заголовок стоит посередине строки, и граница графы режет его: «Вспомогательное» | «оборудование».
    is_bare = quantity is None and not unit and not position.gost
    title = norm_text(f"{name} {position.mark or ''}").strip(" :.")
    if is_bare and QTY_MIXED not in position.flags and _HEADING_RE.fullmatch(title):
        return REASON_HEADING

    # 3. Работа или услуга: отглагольное название либо цена вместо единицы.
    if _WORK_RE.match(n) or (unit is not None and _PRICE_UNIT_RE.match(norm_text(unit))):
        return REASON_WORK

    # 4. Машины и механизмы: ведомость потребностей в них.
    if _MACHINES_SECTION_RE.search(sec) and _MACHINES_HEAD_RE.search(sec):
        return REASON_MACHINES

    # 5. Отходы, мусор и позиции, утратившие ценность.
    if _WASTE_RE.search(n) or _WASTE_RE.search(sec) or _WASTE_NAME_START_RE.match(n) or _WASTE_LOST_RE.search(n):
        return _REASON_WASTE

    # 6. Существующее оборудование: оно не поставляется и не учитывается.
    if "существующ" in n and quantity is None:
        return _REASON_EXISTING

    # 7. Слипшиеся строки таблицы: числа из соседних строк в примечании.
    note = position.note
    if note is not None and (_STUCK_NOTE_RE.match(norm_text(note)) or _is_stuck_block(position)):
        return _REASON_STUCK

    # 8. Норматив или документ вместо позиции.
    if _NORM_RE.fullmatch(n):
        return _REASON_NORM

    # 9. Строка текста без количества: из неё нельзя восстановить позицию.
    if quantity is None and _is_docx_text(position.sources[0] if position.sources else None):
        return _REASON_NO_QTY

    return None


def _is_not_in_supply(position: Position) -> bool:
    """True, если в примечании сказано, что позиция в поставку не входит."""
    note = position.note
    if note is None:
        return False
    text = norm_text(note)
    return bool(_NOT_IN_SUPPLY_RE.search(text) and _SUPPLY_RE.search(text))


def clean_positions(
    positions: PositionList | list[Position],
) -> tuple[list[Position], list[RejectedPosition]]:
    """Отделить реальные позиции от строк, которые позициями не являются.

    Позиции, помеченные как не входящие в поставку, сохраняются, но получают флаг
    ``not_in_supply``. Входные объекты не изменяются: помеченная позиция — это копия.
    """
    items = positions.positions if isinstance(positions, PositionList) else list(positions)

    kept: list[Position] = []
    rejected: list[RejectedPosition] = []

    for position in items:
        n = norm_text(position.name)
        sec = norm_text(position.section or "")

        reason = _reject_reason(position, n, sec)
        if reason is not None:
            rejected.append(RejectedPosition(position=position, reason=reason))
            continue

        if _is_not_in_supply(position):
            kept.append(position.model_copy(update={"flags": [*position.flags, "not_in_supply"]}))
            continue

        kept.append(position)

    return kept, rejected
