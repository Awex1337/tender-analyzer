"""Классификация документов пакета тендера по имени файла и началу текста.

LLM не используется: тип определяется детерминированными правилами по
нормализованному имени документа и началу его текста.
"""

from __future__ import annotations

import re

from tender.ingest.dedup import norm_name
from tender.ingest.inventory import DocType
from tender.ingest.unpack import ARCHIVE_EXTS

__all__ = ["RELEVANT_TYPES", "RULES_VERSION", "classify", "is_relevant"]

#: Версия правил классификации: опись, собранная другой версией, пересобирается.
RULES_VERSION = 11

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
_ESTIMATE_NAMES = ("смет", "нмц", "локальн")
_PROCUREMENT_NAMES = (
    "извещение",
    "документация о закупке",
    "проект договора",
    "обоснование нмц",
)
# Слово целиком и в именительном падеже: «Спецификация к договору» — не договор.
_PROCUREMENT_WORDS = frozenset({"договор", "уведомление", "счет", "зд"})
_REFERENCE_NAMES = (
    "паспорт", "фотоотчет", "заключение", "расчет", "отчет", "обследован", "протокол",
)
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


# Заголовок Word-документа со спецификацией и сколько первых строк считаются заголовком.
_SPEC_TITLE_RE = re.compile(r"(?:\d+[\d.]*\s*)?спецификация\s.*(?:оборудовани|материал|издели)")
_TITLE_LINES = 5


def _title_lines(head: str) -> list[str]:
    """Первые непустые строки текста: среди них заголовок документа."""
    return [line for line in map(norm_name, head.splitlines()) if line][:_TITLE_LINES]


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
    """Тип по имени, которое прямо называет вид документа, или ``None``."""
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
    if (
        _first_hint(name, _PROCUREMENT_NAMES)
        or _PROCUREMENT_WORDS & words
        or any(word.startswith("форм") for word in words)
    ):
        return DocType.PROCUREMENT, "правило 8: закупочная документация"

    hint = _first_hint(name, _ESTIMATE_NAMES) or ("сср" if "сср" in words else None)
    if hint is not None:
        return DocType.ESTIMATE, f"правило 7: смета ({hint})"

    hint = _first_hint(name, _REFERENCE_NAMES) or ("ппо" if "ппо" in words else None)
    if hint is not None:
        return DocType.REFERENCE, f"правило 9: справочный документ ({hint})"

    # Раздел ПД — только с номером тома («100-ПД-ПЗ т1»). Без тома код раздела
    # («ИОС1.1.ГЧ1 Схема сети») — это лист графической части, то есть чертёж.
    if (_SECTION_RE.search(name) or "иос" in words) and _VOLUME_RE.search(name):
        return DocType.PROJECT_SECTION, "правило 10: раздел проекта (том)"
    return None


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
    if any(line.startswith("техническая часть") for line in lines) or (
        any(line.startswith(_TECH_REQUIREMENTS) for line in lines)
        if pdf
        else _TECH_REQUIREMENTS in text
    ):
        return DocType.TECH_PART, "правило 6: техническая часть"
    return None


def classify(
    stem: str, ext: str, head: str = "", answer_book: bool = False
) -> tuple[DocType, str]:
    """Определить тип документа по имени и началу текста.

    Имя важнее текста: в тексте технической части или договора названы и другие
    документы пакета. Порядок: архив, книга расчёта, вид документа в имени,
    чертёж по имени, название документа в тексте, спецификация или чертёж по
    остальным признакам. Первое сработавшее правило даёт ответ.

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
        return named

    if pdf and (_first_hint(name, _DRAWING_NAMES) or "гч" in words or "иос" in words):
        return DocType.SPEC_DRAWING, "правило 11: спецификация или чертеж"

    titled = _by_text(head, pdf)
    if titled is not None:
        return titled

    h = norm_name(head)
    if pdf and (
        "спецификация" in h
        or "перечень элементов" in h
        or _DRAWING_SUBJECT in name
        or _NUMBER_ONLY_RE.fullmatch(name)
    ):
        return DocType.SPEC_DRAWING, "правило 11: спецификация или чертеж"

    if ext.lower() == ".docx" and _has_spec_title(head):
        return DocType.SPEC_DRAWING, "правило 11: спецификация в заголовке"

    return DocType.UNKNOWN, "ни одно правило не сработало"
