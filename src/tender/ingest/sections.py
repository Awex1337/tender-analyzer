"""Разделы проектной документации: что за раздел лежит в файле и что в нём искать.

Состав разделов задан постановлением Правительства РФ от 16.02.2008 № 87 (пункт 3 и
раздел III, редакция от 21.10.2025). Номер раздела ничего не решает: пятый раздел у здания —
инженерные сети, а у линейного объекта — организация строительства. Поэтому раздел
узнаётся по шифру в имени («…-ИОС4») или по названию в имени и на титульном листе.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from enum import Enum

__all__ = ["ESTIMATE_KEY", "OTHER_KEY", "SECTIONS", "Search", "Section", "is_titled", "is_vague_code", "section_label", "section_of_name", "section_of_text"]


class Search(str, Enum):
    """Что искать в разделе."""

    SUPPLY = "оборудование, материалы, работы"
    JOBS = "работы и машины"
    NONE = ""


@dataclass(frozen=True, slots=True)
class Section:
    """Раздел или подраздел проектной документации.

    Attributes:
        key: Постоянное имя для описи и ручных правок.
        label: Название для пользователя, без сокращений.
        search: Что в нём искать в первую очередь.
        title: Выражение для названия, записанного слитно строчными буквами.
        codes: Шифры раздела в имени файла.
        parts: Разделы, которые могут быть названы внутри этого: точнее его самого.
    """

    key: str
    label: str
    search: Search
    title: str
    codes: tuple[str, ...] = ()
    parts: tuple[str, ...] = ()


#: Раздел, для которого в описи есть свой тип документа.
ESTIMATE_KEY = "estimate"

#: Документы вне постановления: гражданская оборона, информационная безопасность и прочее.
OTHER_KEY = "other"

_NETWORKS = ("power", "water", "sewerage", "heating", "communications", "gas")

_ALL: tuple[Section, ...] = (
    Section("explanatory", "Пояснительная записка", Search.SUPPLY, r"пояснительнаязаписка", ("ПЗ",)),
    Section(
        "site", "Схема планировочной организации земельного участка", Search.SUPPLY,
        r"схемапланировочнойорганизацииземельногоучастка", ("ПЗУ", "СПОЗУ"),
    ),
    Section(
        "architecture", "Архитектурные решения", Search.SUPPLY,
        r"(?:объемнопланировочныеи)?архитектурныерешения", ("АР",),
    ),
    Section(
        "structures", "Конструктивные решения", Search.SUPPLY,
        r"конструктивные(?:иобъемнопланировочные)?решения", ("КР",),
    ),
    Section(
        "networks", "Инженерные сети", Search.SUPPLY,
        r"сведенияобинженерномоборудовании", ("ИОС",), (*_NETWORKS, "technology"),
    ),
    Section("power", "Инженерные сети: электроснабжение", Search.SUPPLY, r"системаэлектроснабжения", ("ИОС1",)),
    Section("water", "Инженерные сети: водоснабжение", Search.SUPPLY, r"системаводоснабжения", ("ИОС2",)),
    Section("sewerage", "Инженерные сети: водоотведение", Search.SUPPLY, r"системаводоотведения", ("ИОС3",)),
    Section(
        "heating", "Инженерные сети: отопление, вентиляция, тепловые сети", Search.SUPPLY,
        r"отоплениеи?вентиляция", ("ИОС4",),
    ),
    Section("communications", "Инженерные сети: сети связи", Search.SUPPLY, r"сетисвязи", ("ИОС5",)),
    Section("gas", "Инженерные сети: газоснабжение", Search.SUPPLY, r"системагазоснабжения", ("ИОС6",)),
    # До 2022 года технологические решения были седьмым подразделом инженерных сетей.
    Section("technology", "Технологические решения", Search.SUPPLY, r"технологическиерешения", ("ТХ", "ТР", "ИОС7")),
    Section(
        "line", "Технологические и конструктивные решения линейного объекта", Search.SUPPLY,
        r"технологическиеиконструктивныерешения", ("ТКР",),
    ),
    # «ППО» — ещё и отчёт о предпроектном обследовании, поэтому шифра здесь нет.
    Section("strip", "Проект полосы отвода", Search.SUPPLY, r"проектполосыотвода"),
    Section(
        "line_buildings", "Здания и сооружения линейного объекта", Search.SUPPLY,
        r"зданиястроенияисооружениявходящие", ("ИЛО",),
        ("site", "architecture", "structures", "networks", *_NETWORKS, "technology", "organization",
         "demolition", "environment", "fire", "safe_use", "access"),
    ),
    Section("fire", "Пожарная безопасность", Search.SUPPLY, r"мероприяти[йя]пообеспечениюпожарнойбезопасности", ("ПБ", "МПБ")),
    Section("organization", "Проект организации строительства", Search.JOBS, r"проекторганизациистроительства", ("ПОС", "ОС")),
    Section("demolition", "Снос и демонтаж", Search.JOBS, r"проекторганизацииработпосносу", ("ПОД",)),
    # Смета — отдельный тип документа, здесь она только узнаётся по шифру и названию.
    Section(ESTIMATE_KEY, "Смета на строительство", Search.JOBS, r"сметанастроительство", ("СМ",)),
    Section(
        "environment", "Охрана окружающей среды", Search.NONE,
        r"мероприяти[йя]поохранеокружающейсреды", ("ООС",),
    ),
    Section(
        "safe_use", "Безопасная эксплуатация", Search.NONE,
        r"требованиякобеспечениюбезопасно(?:й|сти)эксплуатации", ("ТБЭ", "ОБЭ", "ЭБ", "ОЭ"),
    ),
    Section("access", "Доступ инвалидов", Search.NONE, r"мероприяти[йя]пообеспечениюдоступаинвалидов", ("ОДИ",)),
    Section(
        "energy", "Энергетическая эффективность", Search.NONE,
        r"мероприяти[йя]пообеспечениюсоблюдениятребованийэнергетическойэффективности", ("ЭЭ",),
    ),
    Section("contents", "Состав проектной документации", Search.NONE, r"состав(?:разделов)?проектнойдокументации", ("СП",)),
    Section(OTHER_KEY, "Иная документация", Search.NONE, r"инаядокументация", ("ГОЧС",)),
)

#: Разделы по постоянному имени, в порядке показа.
SECTIONS: dict[str, Section] = {section.key: section for section in _ALL}

_BY_CODE = {code: section for section in _ALL for code in section.codes}
_TITLES = [(re.compile(section.title), section) for section in _ALL]

# Шифр в конце обозначения («…-КР», «…-ИОС5.1») или в начале имени («КР изм.2», «ИОС4.pdf»).
# Дальше может идти только номер, том, изменение или часть: «ТР-1 10 кВ» — трансформатор.
_CODES = "|".join(sorted((code for code in _BY_CODE if not code[-1].isdigit()), key=len, reverse=True))
# «СП 76», «ТР 10», «ОС» сами по себе значат другое: они считаются только внутри обозначения.
_INNER_CODES = frozenset({"СП", "ТР", "ОС", "СМ"})
_CODE_RE = re.compile(
    rf"(?:^[\d\s._-]*|[\d\w)][-_.]|\b(?:том|раздел(?:\s+пд)?)\s*№?\s*[\d.]*[\s_-]+)(?P<code>{_CODES})\d*(?:\.\d+)*"
    r"(?=$|[\s_.,()-]*(?:$|изм|том|т\.?\s?\d|кн|ч(?:асть)?\.?\s?\d|тч|гч|рев|rev|v\d|от\s|\d{2}\.\d{2}|\())",
    re.IGNORECASE,
)
# Шифры, у которых в рабочей документации бывает другое значение: «ОС» — охранная сигнализация.
_VAGUE_CODES = frozenset({"ОС", "СП", "СМ", "ОЭ", "ЭБ", "ОБЭ", "ЭЭ"})

# После полного обозначения («100-ПД-КР расчет») может стоять что угодно.
_FULL_CODE_RE = re.compile(rf"(?<!\S)(?=\S*\d)[^\s-]+-(?:[^\s-]+-)+(?P<code>{_CODES})\d*(?=$|[\s_.,(])", re.IGNORECASE)
# «ИОС» значит только инженерные сети, что бы ни стояло дальше. «ИОС5.1» пишут и для первой
# части сетей связи, и для электроснабжения (раздел 5, подраздел 1).
_NETWORK_RE = re.compile(r"(?<![а-яёa-z])ИОС(?P<number>\d?)(?P<part>\.\d)?", re.IGNORECASE)
_NETWORK_SECTION = "5"

# Где на титульном листе искать название и сколько знаков после него занимает подраздел.
_HEAD_LIMIT = 1500
_PART_SPAN = 300
# Оглавление или состав проекта: сразу за одним разделом назван следующий.
_LIST_SPAN = 200
_SECTION_WORD_RE = re.compile(r"(?<!под)раздел(?:пд)?№?\d*")


def section_label(key: str | None) -> str:
    """Название раздела для пользователя; незнакомое имя — пустая строка."""
    section = SECTIONS.get(key or "")
    return section.label if section else ""


def _kept(char: str) -> bool:
    return char.isalnum() or char == "№"


def _solid(text: str) -> str:
    """Строчные буквы и цифры подряд: переносы слов и пробелы на титуле бывают любые."""
    return "".join(char for char in text.lower().replace("ё", "е") if _kept(char))


def _before(text: str, count: int) -> str:
    """Начало текста, в котором ``count`` букв и цифр."""
    for index, char in enumerate(text):
        if _kept(char):
            if count == 0:
                return text[:index]
            count -= 1
    return text


def _first(text: str, keys: tuple[str, ...] | None = None) -> tuple[int, int, Section] | None:
    """Название раздела, которое стоит раньше других: начало, конец и раздел."""
    found = [
        (match.start(), -match.end(), section)
        for pattern, section in _TITLES
        if (keys is None or section.key in keys) and (match := pattern.search(text)) is not None
    ]
    if not found:
        return None
    start, end, section = min(found, key=lambda item: item[:2])
    return start, -end, section


def _narrowed(text: str, end: int, section: Section) -> Section:
    """Подраздел, названный сразу после раздела, или сам раздел."""
    part = _first(text[end : end + _PART_SPAN], section.parts) if section.parts else None
    if part is None:
        return section
    return _narrowed(text, end + part[1], part[2])


def _code_of(name: str) -> str | None:
    """Шифр раздела в имени файла; «ИОС» сюда не входит."""
    match = _FULL_CODE_RE.search(name) or _CODE_RE.search(name)
    if match is None:
        return None
    code = match["code"].upper()
    if code in _INNER_CODES and not name[: match.start("code")].strip(" ._-0123456789"):
        return None
    return code


def is_vague_code(stem: str, section: Section) -> bool:
    """Узнан ли раздел по шифру, который может значить и другое."""
    name = unicodedata.normalize("NFC", stem).strip()
    code = _code_of(name)
    return code in _VAGUE_CODES and code in section.codes and _NETWORK_RE.search(name) is None


def is_titled(head: str, section: Section) -> bool:
    """Есть ли название раздела на титульном листе."""
    text = _solid(unicodedata.normalize("NFC", head))[:_HEAD_LIMIT]
    return re.search(section.title, text) is not None


def section_of_name(stem: str) -> Section | None:
    """Раздел по имени файла: шифр обозначения или полное название.

    Args:
        stem: Имя файла без расширения.
    """
    name = unicodedata.normalize("NFC", stem).strip()
    if match := _NETWORK_RE.search(name):
        unclear = match["number"] == _NETWORK_SECTION and match["part"]
        return _BY_CODE["ИОС"] if unclear else _BY_CODE.get(f"ИОС{match['number']}", _BY_CODE["ИОС"])
    if code := _code_of(name):
        return _BY_CODE[code]
    solid = _solid(name)
    found = _first(solid)
    return _narrowed(solid, found[1], found[2]) if found else None


def section_of_text(head: str) -> tuple[Section, str] | None:
    """Раздел по титульному листу: «Раздел 5. Сведения об инженерном оборудовании…».

    Название считается, только если стоит сразу после слова «Раздел». Перечень разделов
    (состав проекта, техническое задание) разделом не считается.

    Args:
        head: Начало текста документа.

    Returns:
        Раздел и текст перед ним; ``None`` — раздел не назван.
    """
    plain = unicodedata.normalize("NFC", head)
    text = _solid(plain)[:_HEAD_LIMIT]
    listed = re.search(r"состав(?:разделов)?проектнойдокументации", text)
    for word in _SECTION_WORD_RE.finditer(text):
        if listed is not None and listed.start() < word.start():
            return None
        found = _first(text[word.end() : word.end() + _LIST_SPAN])
        if found is None or found[0] > 0:
            continue
        end = word.end() + found[1]
        following = _SECTION_WORD_RE.search(text, end, end + _LIST_SPAN)
        if following is not None:
            other = _first(text[following.end() : following.end() + _LIST_SPAN])
            if other is not None and other[0] == 0 and other[2] is not found[2]:
                return None
        return _narrowed(text, end, found[2]), _before(plain, word.start())
    return None
