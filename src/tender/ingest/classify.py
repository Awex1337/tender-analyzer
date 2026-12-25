"""Классификация документов пакета тендера по имени файла и началу текста.

LLM не используется: тип определяется детерминированными правилами по
нормализованному имени документа и началу его текста.
"""

from __future__ import annotations

import re

from tender.ingest.dedup import norm_name
from tender.ingest.inventory import DocType
from tender.ingest.sections import (
    ESTIMATE_KEY,
    Search,
    Section,
    is_titled,
    is_vague_code,
    section_of_name,
    section_of_text,
)
from tender.ingest.unpack import ARCHIVE_EXTS

__all__ = [
    "RELEVANT_TYPES",
    "RULES_VERSION",
    "SECTION_RULE",
    "classify",
    "find_section",
    "is_relevant",
    "section_unclear",
]

#: Версия правил классификации: опись, собранная другой версией, пересобирается.
RULES_VERSION = 15

#: Начало причины у документа, который узнан как раздел проекта.
SECTION_RULE = "правило 10: раздел проекта"

#: Типы документов, которые участвуют в сверке с эталоном.
RELEVANT_TYPES = {
    DocType.VOR,
    DocType.TECH_PART,
    DocType.SPEC_DRAWING,
    DocType.QUESTIONNAIRE,
}

# Буквенные токены имени: цифры и знаки препинания разделяют токены.
_WORD_RE = re.compile(r"[a-zа-я]+")

# Индексы разделов проектной документации в составе имени документа.
_SECTION_RE = re.compile(r"-(пз|пос|под|оос|пб|кр|ос|оэ|сп)(?![а-я])")

# Номер тома в имени: «т1», «т12», «т 3», «т.5» (так подписаны разделы ПД).
_VOLUME_RE = re.compile(r"(?:^|[^а-яa-z])т\.?\s?\d")
# Имя, состоящее только из цифр, пробелов и точек: «1», «01.2».
_NUMBER_ONLY_RE = re.compile(r"[\d\s.]+")

# Подстроки и слова имени для правил 3–11.
_VOR_NAMES = ("ведомость объемов работ",)
_QUESTIONNAIRE_NAMES = ("опросный лист", "опросные листы")
_FACTORY_NAME = "задание заводу"
_TECH_NAMES = ("техническая часть", "техническое задание", "технические требования")
_TECH_WORDS = frozenset({"тчзд", "тчкд", "кд", "тз"})
_PRICE_NAME = "нмц"
_ESTIMATE_NAMES = ("смет", "локальн")
_PROCUREMENT_NAMES = (
    "извещение",
    "документация о закупке",
    "проект договора",
    "обоснование нмц",
)
_BUILDING_TASK = "зд"
# Переписка и договорные бумаги. Слово целиком и в именительном падеже:
# «Спецификация к договору» — не договор.
_LETTER_WORDS = frozenset({"договор", "уведомление", "счет", "протокол"})
_REFERENCE_NAMES = ("паспорт", "фотоотчет", "заключение", "расчет", "отчет", "обследован")
_DRAWING_NAMES = ("схема", "план", "чертеж", "структура")
# Имя называет предмет, а не вид документа: сначала спрашивается текст.
_DRAWING_SUBJECT = "шкаф"

# Названия документов в начале текста: выражение, тип, правило. Из нескольких
# решает то, что стоит раньше: заголовок идёт перед упоминаниями других документов.
_TEXT_TITLES: tuple[tuple[re.Pattern[str], DocType, str], ...] = (
    (re.compile(r"ведомость объемов работ"), DocType.VOR, "правило 3: ведомость объемов работ"),
    (re.compile(r"опросный лист"), DocType.QUESTIONNAIRE, "правило 4: опросный лист"),
    (
        re.compile(r"задание заводу"),
        DocType.QUESTIONNAIRE,
        "правило 4: задание заводу-изготовителю",
    ),
    (
        re.compile(r"программа\s+(?:[\w-]+\s+){0,4}?(?:пнр|пусконаладочн)"),
        DocType.PNR_PROGRAM,
        "правило 5: программа пнр",
    ),
    (re.compile(r"техническое задание"), DocType.TECH_PART, "правило 6: техническая часть"),
    # Отдельные слова не годятся: «локальная сеть» и «сметная документация» есть и в чертежах, и в ТЗ.
    (
        re.compile(r"сметн\w*\s+расчет|локальн\w*\s+(?:ресурсн\w*\s+)?смет|рнмц"),
        DocType.ESTIMATE,
        "правило 7: смета",
    ),
)
_TECH_REQUIREMENTS = "технические требования"
# Эти слова часто встречаются и внутри текста, поэтому считаются только в заголовке.
_TECH_TITLE = (
    re.compile(r"техническая часть|технические требования"),
    DocType.TECH_PART,
    "правило 6: техническая часть",
)


# Заголовок Word-документа со спецификацией и сколько первых строк считаются заголовком.
_SPEC_TITLE_RE = re.compile(r"(?:\d+[\d.]*\s*)?спецификация\s.*(?:оборудовани|материал|издели)")
_TITLE_LINES = 5

# Где искать заголовок, который важнее общих слов имени: он бывает ниже грифа
# утверждения, а в книге Excel каждая ячейка — своя строка. Длинная строка — уже текст.
_WIDE_TITLE_LINES = 10
_TITLE_LENGTH = 120

# Название самого договора, сметы или протокола: дальше другие документы только упомянуты.
_OWN_TITLE_RE = re.compile(
    r"(?<![а-я])(?:договор|уведомление|счет|протокол|паспорт|заключение|отчет|фотоотчет|смета)(?![а-я])"
)


def _title_lines(head: str, count: int = _TITLE_LINES) -> list[str]:
    """Первые непустые строки текста: среди них заголовок документа."""
    return [line for line in map(norm_name, head.splitlines()) if line][:count]


def _has_spec_title(head: str) -> bool:
    """True, когда документ озаглавлен «Спецификация оборудования, изделий и материалов».

    Упоминание спецификации дальше по тексту (например, в договоре) не считается.
    """
    return any(_SPEC_TITLE_RE.match(line) for line in _title_lines(head))


def is_relevant(doc_type: DocType) -> bool:
    """True, когда документ такого типа участвует в сверке с эталоном.

    Args:
        doc_type: Тип документа.

    Returns:
        True для типов из :data:`RELEVANT_TYPES`.
    """
    return doc_type in RELEVANT_TYPES


def _first_hint(text: str, hints: tuple[str, ...]) -> str | None:
    """Первая найденная в ``text`` подстрока из ``hints`` или ``None``."""
    for hint in hints:
        if hint in text:
            return hint
    return None


def _by_name(name: str) -> tuple[DocType, str] | None:
    """Тип по имени, которое прямо называет вид документа, или ``None``.

    Общие слова («смета», «расчет», «форма») сюда не входят: см. :func:`_by_common_word`.
    """
    words = set(_WORD_RE.findall(name))

    if "вор" in words or _first_hint(name, _VOR_NAMES):
        return DocType.VOR, "правило 3: вор в имени"

    if "ол" in words or _first_hint(name, _QUESTIONNAIRE_NAMES):
        return DocType.QUESTIONNAIRE, "правило 4: опросный лист"
    if "ззи" in words or _FACTORY_NAME in name:
        return DocType.QUESTIONNAIRE, "правило 4: задание заводу-изготовителю"

    if "программа" in name and ("пнр" in name or "пусконаладочн" in name):
        return DocType.PNR_PROGRAM, "правило 5: программа пнр"

    if _TECH_WORDS & words or _first_hint(name, _TECH_NAMES):
        return DocType.TECH_PART, "правило 6: техническая часть"

    # Закупочные документы проверяются до смет: «Обоснование НМЦ» — закупочный документ.
    if _first_hint(name, _PROCUREMENT_NAMES) or _BUILDING_TASK in words:
        return DocType.PROCUREMENT, "правило 8: закупочная документация"

    if _PRICE_NAME in name or "сср" in words:
        return DocType.ESTIMATE, "правило 7: смета"
    return None


def _by_common_word(name: str) -> tuple[DocType, str] | None:
    """Тип по общему слову имени или ``None``; заголовок в тексте важнее (:func:`_by_title`)."""
    words = set(_WORD_RE.findall(name))

    if any(word.startswith("форм") for word in words):
        return DocType.PROCUREMENT, "правило 8: закупочная документация"

    hint = _first_hint(name, _ESTIMATE_NAMES)
    if hint is not None:
        return DocType.ESTIMATE, f"правило 7: смета ({hint})"

    hint = _first_hint(name, _REFERENCE_NAMES) or ("ппо" if "ппо" in words else None)
    if hint is not None:
        return DocType.REFERENCE, f"правило 9: справочный документ ({hint})"

    # Раздел ПД — только с номером тома («100-ПД-ПЗ т1»). Без тома код раздела
    # («ИОС1.1.ГЧ1 Схема сети») — это лист графической части, то есть чертёж.
    if (_SECTION_RE.search(name) or "иос" in words) and _VOLUME_RE.search(name):
        return DocType.PROJECT_SECTION, f"{SECTION_RULE} (том)"
    return None


def _by_title(head: str, pdf: bool) -> tuple[DocType, str] | None:
    """Нужный для перечня тип по заголовку документа или ``None``.

    Решает название, которое стоит первым: «Договор подряда», а ниже «Ведомость
    объемов работ» — это договор. Техническая часть в PDF не разбирается, поэтому
    ради неё тип по имени не меняется.
    """
    lines = _title_lines(head, _WIDE_TITLE_LINES)
    text = " ".join(line for line in lines if len(line) <= _TITLE_LENGTH)
    found = [
        (match.start(), doc_type, reason)
        for pattern, doc_type, reason in (*_TEXT_TITLES, _TECH_TITLE)
        if (match := pattern.search(text)) is not None
    ]
    if not found:
        return None
    start, doc_type, reason = min(found, key=lambda item: item[0])
    own = _OWN_TITLE_RE.search(text)
    if own is not None and own.start() < start:
        return None
    if not is_relevant(doc_type) or (pdf and doc_type is DocType.TECH_PART):
        return None
    return doc_type, reason


def _by_text(head: str, pdf: bool) -> tuple[DocType, str] | None:
    """Тип по названию документа в начале текста или ``None``.

    «Технические требования» в PDF считаются только в заголовке: так же
    подписаны примечания на чертежах.
    """
    text = norm_name(head)
    found = [
        (match.start(), doc_type, reason)
        for pattern, doc_type, reason in _TEXT_TITLES
        if (match := pattern.search(text)) is not None
    ]
    if found:
        _, doc_type, reason = min(found, key=lambda item: item[0])
        return doc_type, reason

    lines = _title_lines(head)
    if (
        any(line.startswith(_TECH_REQUIREMENTS) for line in lines)
        if pdf
        else _TECH_REQUIREMENTS in text
        or any(line.startswith("техническая часть") for line in lines)
    ):
        return DocType.TECH_PART, "правило 6: техническая часть"
    return None


def _by_specification(name: str, head: str, ext: str) -> tuple[DocType, str] | None:
    """Спецификация или чертёж по тексту, предмету или номеру вместо имени, или ``None``."""
    text = norm_name(head)
    if ext == ".pdf" and (
        "спецификация" in text
        or "перечень элементов" in text
        or _DRAWING_SUBJECT in name
        or _NUMBER_ONLY_RE.fullmatch(name)
    ):
        return DocType.SPEC_DRAWING, "правило 11: спецификация или чертеж"
    if ext == ".docx" and _has_spec_title(head):
        return DocType.SPEC_DRAWING, "правило 11: спецификация в заголовке"
    return None


# В каких форматах документ нужного типа действительно читается.
_READ_EXTS: dict[DocType, frozenset[str]] = {
    DocType.VOR: frozenset({".xlsx", ".xlsm", ".pdf"}),
    DocType.QUESTIONNAIRE: frozenset({".pdf"}),
    DocType.TECH_PART: frozenset({".docx"}),
}


def _inside_section(section: Section, head: str, ext: str) -> tuple[DocType, str] | None:
    """Тип документа, который назван внутри раздела, или ``None``: файл — сам раздел.

    Раздел не отменяет документ, который программа умеет читать: ведомость объёмов работ
    с титулом «Проект организации строительства» остаётся ведомостью.
    """
    pdf = ext == ".pdf"
    found = _by_title(head, pdf) or _by_text(head, pdf)
    if found is None:
        return None
    if section.key == ESTIMATE_KEY and found[0] is DocType.ESTIMATE:
        return found
    return found if ext in _READ_EXTS.get(found[0], ()) else None


def _as_section(section: Section, ext: str) -> tuple[DocType, str]:
    """Тип документа, который назван разделом проектной документации.

    В PDF нужные страницы ищет опись. В Word искать их нечем, поэтому раздел, где бывает
    оборудование, читается целиком.
    """
    if section.key == ESTIMATE_KEY and ext != ".pdf":
        return DocType.ESTIMATE, "правило 7: смета"
    if ext == ".docx" and section.search is not Search.NONE:
        return DocType.SPEC_DRAWING, f"{SECTION_RULE} ({section.label})"
    return DocType.PROJECT_SECTION, f"{SECTION_RULE} ({section.label})"


def find_section(stem: str, head: str, doc_type: DocType) -> Section | None:
    """Раздел проектной документации, к которому относится документ, или ``None``.

    У отдельного чертежа («…-ИОС1.ГЧ2 План») и у документов своего вида (ведомость,
    опросный лист) раздел не указывается: их вид говорит больше.

    Args:
        stem: Имя файла без расширения.
        head: Начало текста документа.
        doc_type: Тип документа, найденный :func:`classify`.
    """
    if doc_type not in (DocType.PROJECT_SECTION, DocType.SPEC_DRAWING, DocType.ESTIMATE):
        return None
    named, titled = section_of_name(stem), section_of_text(head)
    section = named or (titled[0] if titled else None)
    # Титульный лист точнее шифра: «ИОС5.1» пишут для разных подразделов.
    if named is not None and titled is not None and titled[0].key in named.parts:
        section = titled[0]
    if doc_type is DocType.ESTIMATE:
        return section if section is not None and section.key == ESTIMATE_KEY else None
    if section is None or doc_type is DocType.PROJECT_SECTION:
        return section
    name = norm_name(stem).replace("схема планировочной", "")
    drawing = _first_hint(name, _DRAWING_NAMES) or "гч" in _WORD_RE.findall(name)
    return None if drawing else section


def section_unclear(stem: str, head: str, section: Section | None) -> bool:
    """Раздел узнан только по шифру, а шифр ненадёжен.

    У него есть и другое значение («ОС» — организация строительства и охранная
    сигнализация) или на титульном листе назван другой раздел.
    """
    if section is None or is_titled(head, section):
        return False
    return is_vague_code(stem, section) or section_of_text(head) is not None


def classify(
    stem: str, ext: str, head: str = "", answer_book: bool = False
) -> tuple[DocType, str]:
    """Определить тип документа по имени и началу текста.

    Имя важнее текста: в тексте технической части или договора названы и другие
    документы пакета. Общие слова имени («смета», «расчет», «форма») слабее
    заголовка. Порядок: архив, книга расчёта, вид документа в имени, общее слово
    имени (или заголовок вместо него), чертёж по имени, название документа в
    тексте, спецификация или чертёж по остальным признакам, раздел проектной
    документации по шифру, названию или титульному листу. Первое сработавшее
    правило даёт ответ.

    Args:
        stem: Имя файла без расширения.
        ext: Расширение в нижнем регистре с точкой.
        head: Начало текста документа (может быть пустым).
        answer_book: Признак книги расчёта (лист «Мат»).

    Returns:
        Пара ``(тип документа, короткая причина)``.
    """
    name = norm_name(stem)
    words = _WORD_RE.findall(name)
    pdf = ext.lower() == ".pdf"

    if ext.lower() in ARCHIVE_EXTS:
        return DocType.ARCHIVE, "правило 1: архив"

    if answer_book:
        return DocType.ANSWER_BOOK, "правило 2: книга расчёта"

    named = _by_name(name)
    if named is not None:
        # Техническая часть разбирается только в Word: в другом формате важнее заголовок.
        if named[0] is DocType.TECH_PART and ext.lower() != ".docx":
            return _by_title(head, pdf) or named
        return named

    section = section_of_name(stem)
    common = _by_common_word(name)
    if common is not None:
        # Шифр раздела важнее слов «расчет» и «отчет», но не сметы и не формы.
        if section is not None and common[0] in (DocType.REFERENCE, DocType.PROJECT_SECTION):
            common = _as_section(section, ext.lower())
        return _by_title(head, pdf) or common

    if _LETTER_WORDS & set(words):
        letter = DocType.PROCUREMENT, "правило 8: закупочная документация"
        return _by_title(head, pdf) or _by_specification(name, head, ext.lower()) or letter

    if pdf and (_first_hint(name, _DRAWING_NAMES) or "гч" in words or "иос" in words):
        return DocType.SPEC_DRAWING, "правило 11: спецификация или чертеж"

    before = "" if section is not None else head
    if section is None and (found := section_of_text(head)) is not None:
        # Документ, названный раньше раздела, важнее: раздел в нём только упомянут.
        section, before = found
    titled = _by_text(before, pdf)
    if titled is None and section is not None:
        titled = _inside_section(section, head, ext.lower())
    if titled is not None:
        return titled

    spec = _by_specification(name, head, ext.lower())
    if spec is not None:
        return spec
    if section is not None:
        return _as_section(section, ext.lower())
    return DocType.UNKNOWN, "ни одно правило не сработало"
