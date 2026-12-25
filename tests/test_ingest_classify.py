"""Тесты :mod:`tender.ingest.classify`: по одному на каждое правило."""

from __future__ import annotations

import pytest

from tender.ingest.classify import RELEVANT_TYPES, classify, is_relevant
from tender.ingest.inventory import DocType

# (имя без расширения, расширение, ожидаемый тип, head, answer_book)
_CASES: list[tuple[str, str, DocType, str, bool]] = [
    ("архив", ".zip", DocType.ARCHIVE, "", False),
    ("Расчет", ".xlsx", DocType.ANSWER_BOOK, "", True),
    ("Приложение_ВОР изм 2", ".xlsx", DocType.VOR, "", False),
    ("15ВОР изм 2", ".pdf", DocType.VOR, "", False),
    ("док", ".docx", DocType.VOR, "Ведомость объёмов работ по объекту", False),
    ("12ол1", ".pdf", DocType.QUESTIONNAIRE, "", False),
    ("13ол2", ".pdf", DocType.QUESTIONNAIRE, "", False),
    ("док", ".pdf", DocType.QUESTIONNAIRE, "Опросный лист на насос", False),
    ("14Программа_ПНР насосной", ".pdf", DocType.PNR_PROGRAM, "", False),
    ("ТЧЗД", ".docx", DocType.TECH_PART, "", False),
    ("Текстовая часть ТЧКД_И2 ИЗМ", ".docx", DocType.TECH_PART, "", False),
    ("А1000001-Б2-2030-1-КД", ".docx", DocType.TECH_PART, "", False),
    ("РНМЦ", ".xlsx", DocType.ESTIMATE, "", False),
    ("100_ПД-СМ", ".pdf", DocType.ESTIMATE, "Локальный сметный расчет", False),
    ("Извещение", ".docx", DocType.PROCUREMENT, "", False),
    ("ч. IV Проект Договора", ".docx", DocType.PROCUREMENT, "", False),
    ("Формы", ".docx", DocType.PROCUREMENT, "", False),
    ("Информация", ".docx", DocType.UNKNOWN, "", False),
    ("2.1_паспорт насоса", ".pdf", DocType.REFERENCE, "", False),
    ("8_фотоотчет", ".pdf", DocType.REFERENCE, "", False),
    ("Заключение №12", ".pdf", DocType.REFERENCE, "", False),
    ("100-ПД-ПЗ т1 ", ".pdf", DocType.PROJECT_SECTION, "", False),
    ("100-ПД-ПОС т5", ".pdf", DocType.PROJECT_SECTION, "", False),
    ("100-ПД-ИОС1 т3", ".pdf", DocType.PROJECT_SECTION, "", False),
    ("1", ".pdf", DocType.SPEC_DRAWING, "", False),
    ("01. Схема сети", ".pdf", DocType.SPEC_DRAWING, "", False),
    ("док", ".pdf", DocType.SPEC_DRAWING, "Спецификация оборудования", False),
    ("док", ".docx", DocType.SPEC_DRAWING, "Приложение 3\nСпецификация изделий и оборудования", False),
    ("док", ".docx", DocType.UNKNOWN, "Письмо\n" * 6 + "Спецификация изделий и оборудования", False),
    ("прочее", ".txt", DocType.UNKNOWN, "", False),
    # Составные имена: шифр проекта, раздел, том.
    ("01. А1000001-Б2-2030_1-ИОС1.1.ГЧ1 Схема сети", ".pdf", DocType.SPEC_DRAWING, "", False),
    ("04. А1000001-Б2-2030_1-ИОС1.1.ГЧ5 Структура обмена", ".pdf", DocType.SPEC_DRAWING, "", False),
    ("05. А1000001-Б2-2030-1-ИОС1.2 Связь (Изм.1)", ".pdf", DocType.SPEC_DRAWING, "", False),
    ("100-ПД-ИОС4 т4 ", ".pdf", DocType.PROJECT_SECTION, "", False),
    ("100-ПД-СП  т13 ", ".pdf", DocType.PROJECT_SECTION, "", False),
    ("100-ПД-ООС Изм.1 т6 ", ".pdf", DocType.PROJECT_SECTION, "", False),
    ("10ззи1", ".pdf", DocType.QUESTIONNAIRE, "", False),
    ("док", ".pdf", DocType.QUESTIONNAIRE, "Задание заводу на изготовление шинных опор", False),
    ("Обоснование НМЦД", ".docx", DocType.PROCUREMENT, "Сметный расчет стоимости", False),
    ("100-ПД-ЗД-т2", ".pdf", DocType.PROCUREMENT, "", False),
    ("100ПД-лтр22-ППО", ".pdf", DocType.REFERENCE, "", False),
    ("Отчет по обследованию", ".pdf", DocType.REFERENCE, "", False),
    ("Шкаф ШУВ", ".pdf", DocType.SPEC_DRAWING, "", False),
    ("Титульный лист ТЧКД", ".docx", DocType.TECH_PART, "", False),
    # «т» внутри слова не считается томом: раздел без тома — чертёж.
    ("Схема ИОС1 нет", ".pdf", DocType.SPEC_DRAWING, "", False),
]


@pytest.mark.parametrize(
    ("stem", "ext", "expected", "head", "answer_book"),
    _CASES,
    ids=[f"{stem}|{ext}" for stem, ext, *_ in _CASES],
)
def test_classify(
    stem: str, ext: str, expected: DocType, head: str, answer_book: bool
) -> None:
    doc_type, reason = classify(stem, ext, head=head, answer_book=answer_book)
    assert doc_type is expected
    assert reason.strip()


# (имя, расширение, начало текста, ожидаемый тип): имя важнее слов в тексте.
_NAME_FIRST: list[tuple[str, str, str, DocType]] = [
    (
        "Часть 2 Техническая часть", ".docx",
        "Состав работ\nПрограмма пусконаладочных работ (ПНР) согласуется с заказчиком", DocType.TECH_PART,
    ),
    ("Часть 2 Техническая часть", ".docx", "Приложения: опросный лист, ведомость объемов работ", DocType.TECH_PART),
    ("Техническое задание", ".docx", "Ведомость объемов работ приведена в приложении", DocType.TECH_PART),
    ("Проект договора", ".docx", "Техническое задание приведено в приложении 1", DocType.PROCUREMENT),
    ("Договор подряда", ".docx", "Договор подряда № 1\nВедомость объемов работ приведена в приложении 1", DocType.PROCUREMENT),
    ("Извещение", ".docx", "Опросный лист, техническое задание", DocType.PROCUREMENT),
    ("Сводная смета", ".xlsx", "Локальный сметный расчет\nВедомость объемов работ", DocType.ESTIMATE),
    ("Расчет НМЦ", ".pdf", "Техническая часть", DocType.ESTIMATE),
    ("Паспорт выключателя", ".pdf", "Технические требования", DocType.REFERENCE),
    ("100-ПД-ПЗ т1", ".pdf", "Техническое задание на проектирование", DocType.PROJECT_SECTION),
    ("Схема питания", ".pdf", "Технические требования\nСметный расчет", DocType.SPEC_DRAWING),
    ("Опросный лист на шкаф", ".pdf", "", DocType.QUESTIONNAIRE),
    ("Программа пусконаладочных работ", ".docx", "Техническое задание", DocType.PNR_PROGRAM),
]


@pytest.mark.parametrize(("stem", "ext", "head", "expected"), _NAME_FIRST)
def test_name_beats_text(stem: str, ext: str, head: str, expected: DocType) -> None:
    assert classify(stem, ext, head)[0] is expected


# Общее слово в имени слабее заголовка документа, но сильнее упоминания в тексте.
_COMMON_WORDS: list[tuple[str, str, str, DocType]] = [
    ("Ведомость объемов к смете", ".xlsx", "Ведомость объёмов работ", DocType.VOR),
    ("Расчет объемов", ".xlsx", "Расчет объемов\nВедомость объемов работ", DocType.VOR),
    ("Форма 5", ".xlsx", "Приложение 2\nк договору\nУтверждаю\nДиректор\n1 мая\nВедомость\nобъемов работ", DocType.VOR),
    ("Протокол согласования", ".docx", "Техническое задание", DocType.TECH_PART),
    ("Договор 1 приложение", ".docx", "Приложение к договору\nТехническое задание", DocType.TECH_PART),
    ("Расчет нагрузок", ".pdf", "Опросный лист", DocType.QUESTIONNAIRE),
    ("100-ПД-КР т2", ".pdf", "Опросный лист", DocType.QUESTIONNAIRE),
    ("Протокол", ".docx", "Протокол заседания\nТехническое задание изменено", DocType.PROCUREMENT),
    ("Паспорт насоса", ".docx", "Сведения\n" * 10 + "Опросный лист", DocType.REFERENCE),
    ("Отчет", ".docx", "Сведения о работах. " * 7 + "Ведомость объемов работ", DocType.REFERENCE),
    ("Расчет НМЦ", ".xlsx", "Ведомость объемов работ", DocType.ESTIMATE),
    ("Смета", ".xlsx", "", DocType.ESTIMATE),
    ("Форма 5", ".docx", "Технические требования", DocType.TECH_PART),
    ("Протокол 3", ".docx", "Спецификация оборудования и материалов", DocType.SPEC_DRAWING),
    ("Договор 3", ".pdf", "Спецификация оборудования", DocType.SPEC_DRAWING),
    # Техническая часть разбирается только в Word: PDF и Excel читаются, если внутри другое.
    ("Техническая часть", ".pdf", "Ведомость объемов работ", DocType.VOR),
    ("Техническая часть", ".xlsx", "Ведомость объемов работ", DocType.VOR),
    ("Техническая часть", ".pdf", "Техническое задание\nОпросный лист", DocType.TECH_PART),
    ("5", ".pdf", "Техническая часть", DocType.SPEC_DRAWING),
]


@pytest.mark.parametrize(("stem", "ext", "head", "expected"), _COMMON_WORDS)
def test_title_beats_common_word(stem: str, ext: str, head: str, expected: DocType) -> None:
    assert classify(stem, ext, head)[0] is expected


# (имя, расширение, начало текста, ожидаемый тип): имя ничего не говорит, решает текст.
_TEXT_CASES: list[tuple[str, str, str, DocType]] = [
    # Из названий документов решает первое: остальные только упомянуты.
    ("док", ".docx", "Техническое задание\nПрограмма ПНР, опросный лист", DocType.TECH_PART),
    ("док", ".docx", "Программа пусконаладочных работ\nТехническое задание", DocType.PNR_PROGRAM),
    ("док", ".docx", "Техническая часть\nОбщие сведения", DocType.TECH_PART),
    # «Программа» и «ПНР» в разных местах текста программой ПНР не считаются.
    ("док", ".docx", "Программа ремонтов на год утверждена заказчиком.\nСтоимость ПНР", DocType.UNKNOWN),
    # Отдельные слова сметой документ не делают.
    ("7", ".pdf", "Подключение к локальной сети, сметная документация, СССР", DocType.SPEC_DRAWING),
    ("док", ".pdf", "Локальный сметный расчет", DocType.ESTIMATE),
    ("док", ".pdf", "Локальная ресурсная смета", DocType.ESTIMATE),
    # Примечания чертежа и требования к технике.
    ("7", ".pdf", "План\n" * 6 + "Технические требования", DocType.SPEC_DRAWING),
    ("док", ".docx", "Общие сведения\n" * 6 + "Технические требования", DocType.TECH_PART),
    ("Шкаф управления", ".pdf", "Опросный лист", DocType.QUESTIONNAIRE),
    # Приложение к договору — не договор.
    ("Приложение 2 к договору", ".docx", "Спецификация изделий и материалов", DocType.SPEC_DRAWING),
    ("Приложение Б", ".pdf", "", DocType.UNKNOWN),
]


@pytest.mark.parametrize(("stem", "ext", "head", "expected"), _TEXT_CASES)
def test_text_decides_when_name_is_silent(
    stem: str, ext: str, head: str, expected: DocType
) -> None:
    assert classify(stem, ext, head)[0] is expected


@pytest.mark.parametrize(
    ("doc_type", "expected"),
    [
        (DocType.VOR, True),
        (DocType.TECH_PART, True),
        (DocType.SPEC_DRAWING, True),
        (DocType.QUESTIONNAIRE, True),
        (DocType.ESTIMATE, False),
        (DocType.UNKNOWN, False),
    ],
)
def test_is_relevant(doc_type: DocType, expected: bool) -> None:
    assert is_relevant(doc_type) is expected


def test_relevant_types_cover_relevant_documents() -> None:
    assert RELEVANT_TYPES == {
        DocType.VOR,
        DocType.TECH_PART,
        DocType.SPEC_DRAWING,
        DocType.QUESTIONNAIRE,
    }
