"""Название, разрезанное линиями таблицы на несколько строк.

На части листов линия проведена под каждой строкой текста: номер и количество стоят в
первой строке, а продолжение названия — ниже, в строках без номера и количества. Так же
выглядят заголовок группы («Материалы») и начало следующей позиции, поэтому строка
приклеивается, только если видно, что это продолжение (:func:`continues_name`).
"""

from __future__ import annotations

import re

from tender.pdf.table import RawTable

__all__ = ["continues_name", "is_name_tail"]

#: Наибольший разрыв (pt) между строками одного названия: строки сетки идут вплотную.
_MAX_GAP = 1.0

#: Графы, которые в строке-продолжении могут быть заполнены.
_TAIL_ROLES = ("name", "mark")

#: Начало состава изделия: «в составе:», «в комплекте:» — дальше идут его части.
_PARTS_RE = re.compile(r"(?i)в\s+(?:составе|комплекте)\b")

#: Нумерованный заголовок: «2. Кабельная продукция», «5 Сведения о сетях».
_NUMBERED_TITLE_RE = re.compile(r"\d+(?:\.\d+)*[.)]?\s+[А-ЯЁ][а-яё]{2,}")

#: Название оборвано на предлоге, союзе или переносе: дальше может стоять что угодно.
_CUT_RE = re.compile(
    r"(?:[-‐]|(?<![^\W\d_])(?:на|с|со|из|для|по|в|во|от|до|и|или|без|под|при|к|не|типа|марки|серии))$"
)

#: Стандарт с номером.
_STANDARD_RE = re.compile(r"(?:ГОСТ|ОСТ|ТУ|СТО)\b.*\d")

#: Размер или сечение: «5х4», «3х2,5», «293х250х155».
_SIZE_RE = re.compile(r"\d\s*[хx×]\s*\d")

#: Параметр после запятой: «IP54», «УХЛ4», «АС/DC».
_PARAMETER_RE = re.compile(r"[А-ЯЁA-Z]{2,}(?:\d+|/[А-ЯЁA-Z]+)(?![\w-])")

#: Шифр листа из штампа под таблицей: «0012.0-АБВ-КР-02».
_SHEET_CODE_RE = re.compile(r"(?=\S*\d)[А-ЯЁA-Z\d./]+(?:[-‐][А-ЯЁA-Z\d./]+){2,}")


def _is_mark(text: str) -> bool:
    """True для строки-марки: «ВВГнг(А)-LS 5х4», «ГОСТ 1234-80», «ЩМП-293х250х155».

    Слово из одних заглавных без сечения маркой не считается: «ОРУ 110 кВ» и «КТП-2» —
    так же пишут и заголовки, где стоит оборудование.
    """
    if not any(char.isdigit() for char in text):
        return False
    if _STANDARD_RE.match(text) or _SIZE_RE.search(text):
        return sum(char.isupper() for char in text.split()[0]) > 1
    first = text.split()[0]
    return sum(char.isupper() for char in first) > 1 and any(char.islower() for char in first)


def continues_name(name: str, text: str) -> bool:
    """True, когда строка ``text`` продолжает название ``name``, а не начинает новое.

    Args:
        name: Название, прочитанное до этой строки.
        text: Следующая строка графы названия.
    """
    if not name or not text or _PARTS_RE.match(text) or _NUMBERED_TITLE_RE.match(text):
        return False
    if _SHEET_CODE_RE.fullmatch(text):
        return False
    if _CUT_RE.search(name):
        return True
    first = text[0]
    if first.isalpha() and first.isupper():
        return (name.endswith(",") and bool(_PARAMETER_RE.match(text))) or _is_mark(text)
    # Со знака («* - примечание», «- пункт») начинаются сноски, а не названия.
    return first.isalnum() or first in "(«\"∅Øø±≥≤<>="


def is_name_tail(table: RawTable, offset: int, name: str) -> bool:
    """True, когда строка таблицы на линиях — продолжение названия из строк выше.

    Строка стоит вплотную к предыдущей, и заполнено в ней только название. Марка
    допускается, если название выше оборвано: тогда продолжаются обе графы.

    Args:
        table: Таблица листа.
        offset: Индекс строки.
        name: Название позиции, прочитанное до этой строки.
    """
    if not table.ruled or offset >= len(table.row_gaps) or table.row_gaps[offset] > _MAX_GAP:
        return False
    row = table.rows[offset]
    allowed = {table.roles.get(role) for role in _TAIL_ROLES}
    if any(cell.strip() for index, cell in enumerate(row) if index not in allowed):
        return False
    mark = table.roles.get("mark")
    text = row[table.roles["name"]].strip()
    if mark is not None and row[mark].strip() and not (name.endswith(",") or _CUT_RE.search(name)):
        return False
    return continues_name(name, text)
