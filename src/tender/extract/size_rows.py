"""Общее название над строками с одними размерами.

В спецификациях название часто пишут один раз, отдельной строкой, обычно с двоеточием на конце
(«Труба стальная:», рядом может стоять ГОСТ), а под ним перечисляют размеры: «б=2 мм ∅50»,
«∅80». По отдельности обе строки неполные: у первой нет количества, у второй — названия.
Здесь ищутся такие пары; строка-название уходит в названия размеров под ней, а её марка,
ГОСТ и остальные графы — в пустые графы размеров.
"""

from __future__ import annotations

import re

from tender.schema import Position
from tender.work_words import looks_verbal, name_kind, title_kind

__all__ = ["add_title_mark", "full_name", "is_section_title", "size_titles", "with_title_cells"]

#: Заголовки, под которыми идут самостоятельные изделия, а не размеры одного.
_LIST_TITLE_RE = re.compile(
    r"(?i)\bв\s+(?:составе|комплекте|том\s+числе)\b"
    r"|^(?:\w+\s+)?детали\b"
    r"|^(?:\w+\s+)?(?:материалы|изделия)\s+(?:для|к|на)\b"
    r"|^(?:оборудование|(?:\w+\s+)?(?:материалы|изделия)|состав|комплект\s+поставки|примечани[ея]"
    r"|\w+\s+этаж|итого|всего)\s*(?::|$)"
)

#: Слово названия: по нему строка-название отличается от обозначения.
_WORD_RE = re.compile(r"[А-ЯЁа-яёA-Za-z]{3,}")

#: Слова и единицы, которые бывают внутри размера.
_SIZE_WORDS_RE = re.compile(
    r"(?i)(?<![^\W\d_])(?:толщ|диам|длин|шир|выс|глуб|сеч|разм)[а-яё]*\.?|(?<![^\W\d_])(?:мм2?|см|dn|ду|dy|pn|ру)(?![^\W\d_])"
)

#: Буквы, из которых составлено слово или обозначение: в размере их быть не может.
#: Одиночная буква — имя величины или сторона («б=2», «L=90», «40(h)», «М12»).
_LETTERS_RE = re.compile(r"[^\W\d_]{2,}")

#: Признак размера: знак диаметра, «=», «100х50», число с миллиметрами, «Ду50», «М12», «70/40».
_SIZE_RE = re.compile(
    r"(?i)[∅Øø⌀]\s*\d|=\s*\d|\d\s*[хx×*]\s*\d|\d\s*(?:мм|см)(?![^\W\d_])"
    r"|(?<![^\W\d_])(?:ду|dn|dy|м|m)\s*\d|^\d+(?:[.,]\d+)?\s*/\s*\d+(?:[.,]\d+)?$"
)

#: Размеры, записанные слитно через букву «х»: буква между числами словом не считается.
_TIMES_RE = re.compile(r"(?i)(?<=\d)\s*[хx]\s*(?=\d)")

#: Обозначение стандарта в графе марки.
_STANDARD_RE = re.compile(r"(?i)^(?:ГОСТ|ОСТ|ТУ|СТО)\b")


def _cell(row: list[str], index: int | None) -> str:
    """Текст графы в одну строку; без графы — ``''``."""
    return " ".join(row[index].split()) if index is not None and index < len(row) else ""


def _names_work(name: str) -> bool:
    """Строка называет работу: «Монтаж трубопроводов» — заголовок над материалами, а не их название."""
    return name_kind(name) is not None or title_kind(name) is not None or looks_verbal(name)


def _is_title(row: list[str], roles: dict[str, int]) -> bool:
    """Строка-название: нет ни количества, ни единицы, на конце двоеточие.

    Без двоеточия это название без собственного размера: у «Труба ∅50» под ним может
    стоять «∅80», но это уже другая труба. А слитая на всю строку ячейка без двоеточия —
    заголовок раздела. Название работы без двоеточия к размерам тоже не относится: материал
    ушёл бы вместе с ним в работы.
    """
    name = _cell(row, roles.get("name"))
    marked = name.endswith(":")
    return (
        name[:1].isupper()
        and (marked or not (_SIZE_RE.search(name) or _names_work(name)))
        and _WORD_RE.search(name) is not None
        and _LIST_TITLE_RE.search(name) is None
        # Ячейка, слитая на всю строку, повторяет название во всех графах.
        and all(_cell(row, roles.get(role)) in ("", name if marked else "") for role in ("qty", "unit"))
    )


def is_section_title(name: str) -> bool:
    """Заголовок раздела с двоеточием: «Детали:», «Материалы для монтажа:»."""
    return name.endswith(":") and name[:1].isupper() and _LIST_TITLE_RE.match(name) is not None


def _is_size(name: str) -> bool:
    """В названии только размеры: «б=2 мм ∅50», «70х40(h) / ∅35, L=90 мм»."""
    if _SIZE_RE.search(name) is None:
        return False
    rest = _SIZE_WORDS_RE.sub(" ", _TIMES_RE.sub(" ", name))
    return _LETTERS_RE.search(rest) is None


def size_titles(rows: list[list[str]], roles: dict[str, int]) -> dict[int, int]:
    """Для строк с одними размерами — строка с их общим названием.

    Название действует, пока под ним подряд идут размеры; пустые строки не считаются.
    Строка с двоеточием, под которой сразу стоит полное название, сюда не попадает.

    Args:
        rows: Строки таблицы без шапки.
        roles: Роли граф: ``name``, ``qty``, ``unit`` и другие.

    Returns:
        Словарь «индекс строки с размером → индекс строки-названия».
    """
    found: dict[int, int] = {}
    title: int | None = None
    if "name" not in roles or "qty" not in roles:
        return found
    for offset, row in enumerate(rows):
        if not any(cell.strip() for cell in row):
            continue
        if _is_title(row, roles):
            title = offset
        elif title is not None and _is_size(_cell(row, roles["name"])):
            if any(char.isdigit() for char in _cell(row, roles["qty"])):
                found[offset] = title
        else:
            title = None
    return found


def full_name(title: str, size: str) -> str:
    """Название с размером: «Труба стальная:» и «∅50» дают «Труба стальная ∅50»."""
    return f"{title.strip().rstrip(':').rstrip()} {size.strip()}"


def with_title_cells(row: list[str], title: list[str], roles: dict[str, int]) -> list[str]:
    """Строка размера, где пустые графы взяты из строки-названия.

    Номер, название, количество и единица остаются свои, марку переносит
    :func:`add_title_mark`.
    """
    own = {roles.get(role) for role in ("pos", "name", "qty", "unit", "mark")}
    name = _cell(title, roles.get("name"))
    return [
        title[index]
        if index not in own and not cell.strip() and index < len(title) and _cell(title, index) != name
        else cell
        for index, cell in enumerate(row)
    ]


def add_title_mark(position: Position, title: list[str], roles: dict[str, int]) -> None:
    """Передать позиции марку или ГОСТ общего названия; своё у позиции не затирается."""
    text = _cell(title, roles.get("mark")).strip(" ,;:")
    if not text or text == _cell(title, roles.get("name")).strip(" ,;:"):
        return
    if _STANDARD_RE.match(text):
        if position.gost is None:
            position.gost = text
            return
        same = position.gost == text
    elif position.mark is None:
        position.mark = text
        return
    else:
        same = position.mark == text
    if not same:
        position.note = "; ".join(part for part in (position.note, text) if part)
