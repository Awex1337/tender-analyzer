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
RULES_VERSION = 10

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

# Подстроки правил 7–11: подстрока -> текст правила.
_ESTIMATE_HINTS = ("смет", "сср", "рнмц", "локальн")
_PROCUREMENT_HINTS = (
    "извещение",
    "документация о закупке",
    "проект договора",
    "обоснование нмц",
)
_REFERENCE_HINTS = ("паспорт", "фотоотчет", "заключение", "расчет", "отчет", "обследован")
_DRAWING_HINTS = ("схема", "план", "чертеж", "структура", "шкаф")


# Заголовок Word-документа со спецификацией и сколько первых строк считаются заголовком.
_SPEC_TITLE_RE = re.compile(r"(?:\d+[\d.]*\s*)?спецификация\s.*(?:оборудовани|материал|издели)")
_TITLE_LINES = 5


def _has_spec_title(head: str) -> bool:
    """True, когда документ озаглавлен «Спецификация оборудования, изделий и материалов».

    Упоминание спецификации дальше по тексту (например, в договоре) не считается.
    """
    lines = [line for line in map(norm_name, head.splitlines()) if line][:_TITLE_LINES]
    return any(_SPEC_TITLE_RE.match(line) for line in lines)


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


def classify(
    stem: str, ext: str, head: str = "", answer_book: bool = False
) -> tuple[DocType, str]:
    """Определить тип документа по имени и началу текста.

    Правила применяются по порядку, первое сработавшее правило даёт ответ:
    архив, книга расчёта, ВОР, опросный лист, программа ПНР, техническая часть,
    смета, закупочная документация, справочные документы, раздел проекта,
    спецификация или чертеж.

    Args:
        stem: Имя файла без расширения.
        ext: Расширение в нижнем регистре с точкой.
        head: Начало текста документа (может быть пустым).
        answer_book: Признак книги расчёта (лист «Мат»).

    Returns:
        Пара ``(тип документа, короткая причина)``.
    """
    name = norm_name(stem)
    h = norm_name(head)
    words = _WORD_RE.findall(name)
    both = f"{name}\n{h}"

    if ext.lower() in ARCHIVE_EXTS:
        return DocType.ARCHIVE, "правило 1: архив"

    if answer_book:
        return DocType.ANSWER_BOOK, "правило 2: книга расчёта"

    if "вор" in words:
        return DocType.VOR, "правило 3: вор в имени"
    if "ведомость объемов работ" in both:
        return DocType.VOR, "правило 3: ведомость объемов работ"

    if "ол" in words or "опросный лист" in h:
        return DocType.QUESTIONNAIRE, "правило 4: опросный лист"
    if "ззи" in words or "задание заводу" in h:
        return DocType.QUESTIONNAIRE, "правило 4: задание заводу-изготовителю"

    if "программа" in both and ("пнр" in both or "пусконаладочн" in both):
        return DocType.PNR_PROGRAM, "правило 5: программа пнр"

    if (
        {"тчзд", "тчкд", "кд", "тз"} & set(words)
        or "техническая часть" in name
        or "техническое задание" in h
        or "технические требования" in h
    ):
        return DocType.TECH_PART, "правило 6: техническая часть"

    # Закупочные документы по имени проверяются до смет: в тексте «Обоснования
    # НМЦД» есть слово «смета», но по ТЗ это закупочный документ.
    hint = _first_hint(name, _PROCUREMENT_HINTS)
    if hint is not None or any(word.startswith("форм") for word in words) or "зд" in words:
        return DocType.PROCUREMENT, "правило 8: закупочная документация"

    hint = _first_hint(both, _ESTIMATE_HINTS)
    if hint is not None:
        return DocType.ESTIMATE, f"правило 7: смета ({hint})"

    hint = _first_hint(name, _REFERENCE_HINTS) or ("ппо" if "ппо" in words else None)
    if hint is not None:
        return DocType.REFERENCE, f"правило 9: справочный документ ({hint})"

    # Раздел ПД — только с номером тома («822-ИД-ПЗ т1»). Без тома код раздела
    # («ИОС1.1.ГЧ1 Схема ИТС») — это лист графической части, то есть чертёж.
    if (_SECTION_RE.search(name) or "иос" in words) and _VOLUME_RE.search(name):
        return DocType.PROJECT_SECTION, "правило 10: раздел проекта (том)"

    if ext.lower() == ".pdf" and (
        "спецификация" in h
        or "перечень элементов" in h
        or _first_hint(name, _DRAWING_HINTS) is not None
        or _NUMBER_ONLY_RE.fullmatch(name)
        or "гч" in words
        or "иос" in words
    ):
        return DocType.SPEC_DRAWING, "правило 11: спецификация или чертеж"

    if ext.lower() == ".docx" and _has_spec_title(head):
        return DocType.SPEC_DRAWING, "правило 11: спецификация в заголовке"

    return DocType.UNKNOWN, "ни одно правило не сработало"
